"""The engine: follow each market's price and Polymarket order books, re-evaluate on every update,
log the paper bets of the main strategy and of every lab variant, and hand the main strategy's
signals to the live trader.

A market is an asset in windows of a given length (BTC 15-minute, SOL 5-minute, ...). The main
strategy runs on the markets in cfg.assets x cfg.window_minutes; the lab runs on every market.

Two modes:
- streaming (default): Chainlink prices and order books arrive over websockets and every
  update is evaluated within milliseconds.
- REST (--rest, and the tests): poll Coinbase and the order books once a second.
"""
import asyncio
import collections
import dataclasses
import functools
import gc
import logging
import os
import subprocess
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor

import json
import math

from . import align, calibration, chains, drop, export, papertests, proof, feeds, fills, hedge, lab, livefit, lead, marketcheck, race, realgap, refine, research, riskreward, rrlab, predict, smart, stakes, startup, stats, archive, stocks, streaks, wallets
from .live import BOOK_REFUSED_SQL, LiveTrader, reject_reason
from .health import Health
from .notify import Notifier
from .periods import period_starts
from .model import (VolatilityEstimator, fair_up_probability, fair_up_probability_twap, norm_cdf, t3_cdf,
                    taker_fee_per_share)
from .atlas import Atlas
from .atlas_mail import AtlasMail
from .equity import Equities, EquityStore, move_out_of
from .lagwatch import LagWatch
from .paper import Fill, buy_shares, find_bet, find_lead, find_lock, find_lottery, settle_pnl, simulate_buy
from .store import Store, connect

log = logging.getLogger("polybot")
MARKET_CHECK_GAP = 900  # seconds between market checks
STREAKS_GAP = 3600  # seconds between streak studies (streaks.py)


def _version():
    """The version number shown in the header (polybot/VERSION: 1.1, 1.11, 1.12, ...)."""
    try:
        with open(os.path.join(os.path.dirname(__file__), "VERSION"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _commit():
    """The running commit, for when the exact build matters."""
    commit = os.environ.get("RENDER_GIT_COMMIT") or os.environ.get("RAILWAY_GIT_COMMIT_SHA")
    if not commit:
        try:
            commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=2,
                                    cwd=os.path.dirname(__file__)).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            commit = ""
    return commit[:7]


VERSION = _version()
COMMIT = _commit()


def _best(levels, pick):
    """The lowest (pick=min) or highest (max) price among a book's levels [(price, shares), ...], None when there are
    none. (21.11.2026: a decision asked for this nine times, each one walking the whole side a level at a time in
    Python, a seventh of a decision's time. The smallest level is found in one step: levels compare by their price
    first.)"""
    if not levels:
        return None
    try:
        return pick(levels)[0]
    except TypeError:  # (not a list of pairs: the old way)
        return pick((p for p, _ in levels), default=None)


@functools.lru_cache(maxsize=4096)
def _rule(key):
    try:
        return lab.Variant.from_key(key)
    except Exception:
        return None


def _entry(key):
    """A rule's entry from the research (lab.Variant.entry): (kind, number) or (None, 0)."""
    v = _rule(key)
    return lab.entry_of(v) if v else (None, 0)


def _lab_only(variant, mode="sim"):
    """Both-sides rules: the lock rules (hedge.py) run in the lab and the simulation (the owner, 30.10.2026), not yet
    with real money; the old ones in the lab only."""
    if variant.startswith("cons"):
        # (the consensus rule decides on the lab's votes, which only the lab has: in the simulation or with real money it
        # read its price cap as an edge and could never enter, silently; 07.11.2026, the audit)
        raise ValueError("ניסוי ההסכמה רץ רק במעבדה: הוא מחליט לפי ההצבעה של אסטרטגיות המעבדה")
    if variant.startswith(lab.SMART_CLASSIC + "|") and mode == "live":
        raise ValueError("החכמה הקלאסית רצה רק בסימולציה: היא שם להשוואה מול החכמה הנוכחית")
    if variant.startswith(lab.SMART_MAKER + "|") and mode == "live":
        raise ValueError("החכמה · עושה שוק רצה בינתיים רק בסימולציה: לכסף אמיתי עוד אין לה הזמנות ממתינות אמיתיות")
    if lab.family(variant) == "pair" and (mode == "live" or not variant.startswith("both")):
        raise ValueError("נעילת שני הצדדים רצה בינתיים רק במעבדה ובסימולציה: לכסף אמיתי עוד אין לה ביצוע"
                         if variant.startswith("both") else "אסטרטגיית שני הצדדים רצה בינתיים רק במעבדה")


# The taker rules whose simulation positions the exit's shadow follows (Tracker._exit_shadow): Try A and Try E.
EXIT_SHADOW = ("twap|0.12|10-60", "twap|0.12|10-60|c20|gnu")


class Tracker:
    """Follows one market through its consecutive windows."""

    def __init__(self, asset, cfg, store, api=feeds, live=None, source_name="coinbase", dispatch=None,
                 lookup=None, main=True, variants=(), record_seconds=1.0, main_rule=None):
        # cfg here is the market's own config: cfg.window_minutes is this market's window length.
        self.asset, self.cfg, self.store, self.api, self.live = asset, cfg, store, api, live
        self.minutes = cfg.window_minutes
        # The main strategy's rule on this market (a lab.Variant), or None if the market is
        # lab-only. By default the configured rule; the owner can promote a proven lab rule.
        if main and main_rule is None:
            main_rule = lab.Variant(cfg.min_edge, cfg.min_seconds_left, cfg.max_seconds_left, cfg.resolution)
        # A market can run several rules side by side (the simulation's, and separately real money's):
        # each bets at most once a window. The first one drives the dashboard's reading of the market.
        self.main_rules = [main_rule] if main_rule else []
        self.calib_k = 1.0  # set by the engine from calibration.calibrate
        self.blend = None  # (a, b): the learned mix of model and market price, when it earned its place
        self.lagwatch = None  # the engine's "who moves first" meter (lagwatch.py), when it runs
        self.smart = None  # "החכמה" on this market: its fit, its state and real money's facts (Engine._apply_smart)
        self.smart_diag = {}  # (and what it did with the last second: why no entry, the closest it came this hour)
        self.smart_tries = {}  # (mode, round) -> (orders refused, when the last one went): its tries again (_smart_retry)
        self.smart_classic = None  # "החכמה הקלאסית" on this market: its fit and state (Engine._apply_smart)
        self.classic_diag = {}  # its last word here (why it didn't enter), for the silent strategies' list
        self.smart_shadow = None  # (the round its guard's held-back order went as a shadow, "guarded")
        self.smart_paid = (None, 0.0)  # (the simulation's amount in this round: real money's round cap, mirrored)
        self.smart_pos = {}  # mode -> החכמה's position in this round (the simulation's, or the guard's shadow): its exit
        self.smart_exit_wait = []  # (exits decided, on their way to the book at real money's delay)
        self.smart_exit_on = False  # the smart exit for real in the simulation here: where its shadow proved it (Engine)
        self.xs_pos, self.xs_wait = [], []  # the exit's shadow on the taker rules (EXIT_SHADOW): positions held, exits on their way
        self.smart_bid = None  # (החכמה · עושה שוק: its resting bid in the simulation, and its counts since the start)
        self.smart_bids = {"placed": 0, "filled": 0}
        # Whether the simulation's and real money's decisions use that mix (the owner's choice). The
        # lab never does: it measures our own model, which a mix leaning on the market would hide.
        self.blend_sim = self.blend_live = True
        self.min_ratio = self.max_ratio = 0.0  # risk/reward range on the main strategy, set by the engine
        self.live_rules = []  # real money's own rules on this market (none: real money doesn't trade it)
        self.proof = None  # the proof test's rule on this market: {"key", "shares", "ok"} (proof.py)
        self.proofs = {}  # every proof test running on this market, by its rule's key: {"shares" or "stake", "ok"}
        self.on_skip = None  # the engine's record of why a signal didn't become a trade
        self.sim_on = True  # the owner can switch the crypto strategy's simulation off
        self.sim_stake = cfg.stake_usd  # dollars per simulated main-strategy bet (the owner's setting)
        self.sim_copies = self.live_copies = 1  # entries into each approved trade (the money strip)
        self.can_open = None  # the engine's check: room under the open-trade and daily-loss limits
        self.variants = list(variants)
        self.record_seconds = record_seconds
        self.source_name = source_name
        # How slow work (HTTP lookups, live orders) runs: inline by default, on a
        # thread pool when streaming so the event loop never blocks.
        self.dispatch = dispatch or (lambda fn, *args: fn(*args))
        self.lookup = lookup
        self.vol = VolatilityEstimator(cfg.vol_lookback_seconds)  # Chainlink: what the market resolves on
        self.fast_recent = {}  # source -> the last ~15s of its prices, for the nowcast
        self.fast_vol = {}  # source -> one-second samples, for volatility
        self.recorded_vol = self._recorded_vol(asset, cfg, store)  # the run before a restart
        self.price = self.price_ts = None
        self.window = None
        self.market = None
        self.market_cfg = cfg  # cfg with this market's own fee schedule
        self.next_market = None  # the next window's market, fetched ahead of time
        self.opens = {"twap": None, "point": None}
        self.pair_legs = {}
        self.both = {}  # lock rule (hedge.py) -> its position and orders in this window
        self.live_rests = {}  # rule -> after a refusal, real money's bid at the price seen (entry "r"), until its time
        self.live_sent = set()  # (window, side) real money sent an order to in this window
        self.final_gates = None  # "the final" strategy's ways with real money (Engine.final): {"keys", "calm", "together", "avoid"}
        self._ask_hist = {"up": collections.deque(maxlen=60), "down": collections.deque(maxlen=60)}
        self.real_delay = None  # seconds a real order takes to meet the book (Engine.real_delay): the shadow orders'
        self.mirror = None  # the crypto lab into real money: {"keys": the strategies at stage 2 and up, "all": bool}
        self.mirror_taken = set()  # (window, side) real money entered through it (one entry a round and side)
        self.sim_both = {}  # the same, the simulation's
        self.open_guesses = {}
        self._why_live_at = {}  # rule -> when real money's reasons for not trading were last looked at  # window start -> the price to beat shown when the opening wasn't measured
        self.main_done = set()  # rule keys the simulation bet with in this window
        self.live_done = set()  # rule keys real money traded (or tried) in this window
        self.lab_done = set()  # variant keys done for this window (bet as many times as they may)
        # Variants that may enter several times a window: key -> (entries so far, when the last was).
        self.lab_entries, self.main_entries, self.live_entries = {}, {}, {}
        self.lab_votes = {}  # rule key -> the side it entered in this window (the consensus rules count them)
        self.good = set()  # the lab's good rules on this market (promising and up): set by the engine
        self.maker_orders = {}
        self.sim_maker_orders = {}  # the simulation's maker strategies' resting orders in this window
        self.live_maker_want = {}  # real money's maker strategies: where each wants its order now...
        self.live_maker_have = {}  # ...and the real order resting on Polymarket (engine thread and orders share it)
        self._maker_lock = threading.Lock()
        self.lab_orders = []  # the lab's orders on their way to Polymarket (see lab_fill_delay)
        self.lab_pending = []  # entries from the research, still open: intents kept, bids standing (_pending_run)
        # The research's gates (lab.Variant.gate): the lab's recent trades winning (set by the engine); this round's
        # trades signed, the last minute (the buying flow); the price in 5-second buckets, an hour (breakouts); our
        # model fed by Binance's futures, when a rule here reads it.
        self.hot = lambda: False
        self.flow = collections.deque()
        self.buckets = collections.deque()
        self.alt = None
        self._uses_f = (None, False)
        self.live_intents = {}  # real money's refused orders kept open (entry "i"): rule key -> {"until", "steady", "window"}
        self.last_lookup = self.last_prefetch = 0.0
        self.last_record = 0.0
        self.snapshot = {"asset": asset, "minutes": self.minutes}
        self._set_market_cfg(None)

    @property
    def main(self):
        return bool(self.main_rules)

    @property
    def main_rule(self):
        return self.main_rules[0] if self.main_rules else None

    @property
    def live_rule(self):
        return self.live_rules[0] if self.live_rules else None

    @property
    def bets_this_window(self):
        return len(self.main_done)

    def set_main_rule(self, rule, record_seconds):
        self.set_main_rules([rule] if rule else [], record_seconds)

    def set_main_rules(self, rules, record_seconds):
        self.main_rules, self.record_seconds = list(rules), record_seconds
        self._set_market_cfg(self.market)

    def _rule_cfg(self, rule):
        """The simulation's sizing and filters for one of this market's rules (a rule that enters
        several times a window spends its share of the stake each time)."""
        # (the same for every decision until the market's terms, the filter or the amount change: kept, not built
        # again at each decision; 21.11.2026)
        base = (self.market_cfg, self.min_ratio, self.max_ratio, self.sim_stake)
        kept = self.__dict__.setdefault("_rule_cfgs", {})
        hit = kept.get(rule)
        if hit is not None and hit[0][0] is base[0] and hit[0][1:] == base[1:]:
            return hit[1]
        cfg = dataclasses.replace(self.market_cfg, min_edge=rule.min_edge, min_ratio=max(rule.ratio, self.min_ratio),
                                  max_ratio=self.max_ratio, stake_usd=(rule.stake or self.sim_stake) / lab.entries(rule))
        if len(kept) > 300:
            kept.clear()
        kept[rule] = (base, cfg)
        return cfg

    @property
    def key(self):
        return f"{self.asset}-{self.minutes}m"

    @property
    def window_seconds(self):
        return self.minutes * 60

    @property
    def open_price(self):
        return self.opens[self.cfg.resolution]

    # REST mode: one poll per second.
    def step(self, now):
        self.on_price(now, self.api.spot_price(self.asset))
        if self.market is None and now - self.last_lookup >= 10:
            self._lookup(self.window)
        up = down = None
        if self.market:
            up = (*self.api.order_book(self.market["up_token"]), now)
            down = (*self.api.order_book(self.market["down_token"]), now)
        self.evaluate(now, up, down, record=True)

    def on_price(self, ts, price):
        """A new price, stamped with its source's time. Rolls the window when it crosses a boundary."""
        if self.price_ts is not None and ts <= self.price_ts:
            return
        self.price, self.price_ts = price, ts
        self.vol.add(ts, price)
        b = int(ts // 5) * 5
        if self.buckets and self.buckets[-1][0] == b:
            _, hi, lo, _ = self.buckets[-1]
            self.buckets[-1] = (b, max(hi, price), min(lo, price), price)
        else:
            self.buckets.append((b, price, price, price))
            while self.buckets and self.buckets[0][0] < ts - 3700:
                self.buckets.popleft()
        start = feeds.window_start(ts, self.minutes)
        if start != self.window:
            self._new_window(start, ts, price)

    # Fast prices: straight from Binance and Coinbase (tens of ms), and Binance through
    # Polymarket's relay (about a second, the fallback). Preference order for volatility.
    FAST_SOURCES = ("binance", "coinbase", "relay")

    def on_fast(self, ts, price, source="relay"):
        recent = self.fast_recent.setdefault(source, collections.deque())
        if recent and ts <= recent[-1][0]:
            return
        recent.append((ts, price))
        while recent[0][0] < ts - 15:
            recent.popleft()
        # Volatility from one-second samples: finer sampling mostly measures bid/ask noise.
        series = self.fast_vol.setdefault(source, VolatilityEstimator(self.cfg.vol_lookback_seconds))
        if not series.samples or ts - series.samples[-1][0] >= 1.0:
            series.add(ts, price)

    def nowcast(self, now, only=None):
        """(price, info_ts): the Chainlink price brought up to the present.

        Chainlink arrives ~1.2s late and the order book doesn't wait for it. Each fresh fast
        source says how much the market moved since the Chainlink timestamp; their average move
        is applied. Only moves are used, never levels (Binance quotes in USDT, and every venue's
        level differs a little from Chainlink's aggregate). Falls back to the raw Chainlink
        price when no fast source is fresh.
        """
        moves, newest = [], None
        for source, recent in self.fast_recent.items():
            # (Binance's futures: only for the rules that read them, gate "f"; never in our model's own price)
            if not recent or (source != only if only else source == "binance_fut"):
                continue
            ts_now, p_now = recent[-1]
            if ts_now <= self.price_ts or now - ts_now > self.cfg.max_price_age:
                continue
            p_then = next((p for ts, p in reversed(recent) if ts <= self.price_ts), None)
            if p_then:
                moves.append(p_now / p_then)
                newest = max(newest or 0.0, ts_now)
        if moves:
            return self.price * sum(moves) / len(moves), newest
        if only:  # (no fresh futures price: our model's own)
            return self.nowcast(now)
        return self.price, self.price_ts

    def _fut_price(self, now):
        """Binance's futures brought to Chainlink's level (nowcast's way: only their move), or None when they're not fresh."""
        recent = self.fast_recent.get("binance_fut")
        if not recent or now - recent[-1][0] > self.cfg.max_price_age or recent[-1][0] <= (self.price_ts or 0):
            return None
        return self.nowcast(now, only="binance_fut")[0]

    def _smart_inputs(self, now, seconds_left):
        """The momentum and futures experts' readings now, as their rows are built (smart.window_rows): the coin's log move
        over the last minute in this round, and our model fed by the futures (None without them)."""
        price = self.nowcast(now)[0] if self.price else None
        back = self.vol.price_at(now - 60) if self.window and now - 60 >= self.window else None
        mom = math.log(price / back) if price and back else None
        pf = self._fut_price(now)
        mf = None
        if pf:
            end = self.window + self.window_seconds
            mf = self._fair("twap", pf, now, seconds_left, self.volatility(), end, now)
        return mom, mf

    def volatility(self):
        """Per-second volatility from the best fast source with enough history: Chainlink's
        aggregated prices move more smoothly than the market, which understates risk."""
        for source in self.FAST_SOURCES:
            series = self.fast_vol.get(source)
            if series and series.history_seconds() >= self.cfg.vol_min_seconds:
                return series.per_sqrt_second()
        if self.vol.history_seconds() >= self.cfg.vol_min_seconds:
            return self.vol.per_sqrt_second()
        # Just restarted: the prices recorded before the restart stand in until the new ones
        # cover enough time, as long as the restart was short (not prices from hours ago).
        rec = self.recorded_vol
        if (rec and self.price_ts is not None and rec.samples[-1][0] >= self.price_ts - self.RECORDED_GAP
                and rec.history_seconds() >= self.cfg.vol_min_seconds):
            return rec.per_sqrt_second()
        return None

    RECORDED_GAP = 600  # the longest restart whose recorded prices still stand in

    @staticmethod
    def _recorded_vol(asset, cfg, store):
        """The prices recorded in the last lookback period (a sample a second), or None."""
        try:
            rows = store._x("SELECT ts, price FROM ticks WHERE +asset = ? AND ts > ? AND price > 0 ORDER BY ts",
                            (asset, time.time() - cfg.vol_lookback_seconds))
        except Exception:
            return None
        series = VolatilityEstimator(cfg.vol_lookback_seconds)
        for ts, price in rows:
            if not series.samples or ts - series.samples[-1][0] >= 1.0:
                series.add(ts, price)
        return series if len(series.samples) >= 2 else None

    def _fair(self, resolution, price, info_ts, seconds_left, vol, end, now):
        # "twapt": the same TWAP reading, priced with fat tails (Student's t) instead of the normal curve.
        fat = resolution == "twapt"
        resolution = "twap" if fat else resolution
        open_price = self.opens[resolution]
        if not (vol and open_price):
            return None
        if resolution == "twap":
            L = self.cfg.twap_seconds
            realized = None
            if seconds_left < L:
                start = end - L
                realized = self.vol.twap(start, now)
                # The last stretch since the latest Chainlink value is better
                # estimated by the nowcast than by holding the stale value.
                gap_from = max(start, self.price_ts)
                if realized is not None and now > gap_from and info_ts > self.price_ts:
                    realized += (price - self.price) * (now - gap_from) / (now - start)
            return fair_up_probability_twap(price, open_price, seconds_left, vol, L, realized,
                                            cdf=t3_cdf if fat else norm_cdf)
        return fair_up_probability(price, open_price, seconds_left, vol)

    # Real money and the simulation enter only on a price and a book under SHARP seconds old (21.11.2026, the owner:
    # "we must understand how to get into these trades"). His month of real orders, each beside the simulation's order of
    # the same moment (489 of them): 106 were sent on a price or a book a second old or more. 43 of those got in, 30% of
    # them won, -$103.24 (51 cents lost on each dollar), in each half of the month alike; on the same orders the
    # simulation counted itself +$133.21. The other 383: 52% won, 5 cents lost on the dollar. An old book is an offer that
    # is gone by the time the order arrives (21% got in on a book a second old) or one left there for whoever knows less;
    # an old price is an edge that isn't there. The lab is left as it was: its orders say what the gate costs.
    SHARP = 1.0
    STALE = {"price": "המחיר מהבורסות בן שנייה ויותר: על מחיר ישן לא נכנסים",
             "book": "ספר ההזמנות בן שנייה ויותר: ההצעה שרואים כנראה כבר לא שם"}

    def _stale(self):
        """Why not to enter now: the price or the book is SHARP seconds old or more ("price" / "book"), or None."""
        price_age, book_age = getattr(self, "_ages", None) or (None, None)
        if price_age is not None and price_age >= self.SHARP:
            return "price"
        if book_age is not None and book_age >= self.SHARP:
            return "book"
        return None

    def evaluate(self, now, up_book, down_book, record=False):
        """Recompute fair probabilities against the current books; bet where the edge is there.

        up_book / down_book: (bids, asks, ts) or None.
        """
        cfg = self.cfg
        self._bids = {"up": up_book[0] if up_book else [], "down": down_book[0] if down_book else []}
        self._asks = {"up": up_book[1] if up_book else [], "down": down_book[1] if down_book else []}
        for side in ("up", "down"):  # (the offers of the last seconds: "calm or moving", the final strategy's gate)
            a = _best(self._asks[side], min)
            if a is not None:
                self._ask_hist[side].append((now, a))
        if self.price is None or self.window is None:
            return
        end = self.window + self.window_seconds
        seconds_left = end - now
        price, info_ts = self.nowcast(now)
        price_age = max(0.0, now - info_ts)
        # Clamped: Polymarket's clock can run a few tens of milliseconds ahead of ours.
        book_age = max(0.0, now - up_book[2], now - down_book[2]) if up_book and down_book else None
        vol = self.volatility()
        raw = {r: self._fair(r, price, info_ts, seconds_left, vol, end, now) for r in ("twap", "point", "twapt")}
        # Decisions use calibrated probabilities; the raw ones are stored with each bet, so
        # calibration is always fitted on what the model said, never on its own corrections.
        up_mid = ((_best(up_book[0], max) + _best(up_book[1], min)) / 2
                  if up_book and up_book[0] and up_book[1] else None)
        cal = {r: calibration.apply(p, self.calib_k) for r, p in raw.items()}
        blended = ({r: (calibration.blend(p, up_mid, *self.blend) if p is not None else None) for r, p in raw.items()}
                   if self.blend and up_mid is not None else None)
        fair = blended if blended and self.blend_sim else cal  # the simulation's view (and the dashboard's)
        fair_live = blended if blended and self.blend_live else cal
        self.alt = None
        if self.uses_futures():  # (gate "f": the same model, fed by Binance's futures)
            pf, info_f = self.nowcast(now, only="binance_fut")
            raw_f = {r: self._fair(r, pf, info_f, seconds_left, vol, end, now) for r in ("twap", "point", "twapt")}
            cal_f = {r: calibration.apply(p, self.calib_k) for r, p in raw_f.items()}
            bl_f = ({r: (calibration.blend(p, up_mid, *self.blend) if p is not None else None) for r, p in raw_f.items()}
                    if self.blend and up_mid is not None else None)
            self.alt = {"cal": cal_f, "fair": bl_f if bl_f and self.blend_sim else cal_f,
                        "live": bl_f if bl_f and self.blend_live else cal_f, "raw": raw_f}
        rule = self.main_rule
        resolution = lab.reading(rule) if rule else cfg.resolution  # (a lottery or several-entries rule reads twap)
        fair_up = fair[resolution]

        up_bids, up_asks = (up_book[0], up_book[1]) if up_book else ([], [])
        down_bids, down_asks = (down_book[0], down_book[1]) if down_book else ([], [])
        tick = dict(
            ts=now, asset=self.asset, minutes=self.minutes, window_start=self.window, price=price,
            open_price=self.open_price, seconds_left=seconds_left, vol=vol, fair_up=fair_up,
            up_bid=_best(up_bids, max), up_ask=_best(up_asks, min),
            down_bid=_best(down_bids, max), down_ask=_best(down_asks, min),
            price_age=price_age, book_age=book_age, fair_raw=raw[resolution],
        )
        # (the second's recording is a write to the database: after real money's rules, never before them)
        due = record or now - self.last_record >= self.record_seconds
        if due:
            tick["fut_price"] = self._fut_price(now)
        fresh = price_age <= cfg.max_price_age and book_age is not None and book_age <= cfg.max_book_age
        self._ages = (price_age, book_age)
        # Past the window's end the next window's first Chainlink price hasn't arrived
        # yet (it comes ~1.2s late): show the old window as closed, never negative.
        self.snapshot = dict(tick, seconds_left=max(0.0, seconds_left), rolling=seconds_left <= 0,
                             market_found=bool(self.market), warming_up=vol is None,
                             joined_midway=self.open_price is None, bets_this_window=self.bets_this_window,
                             fresh=fresh, fair_up_raw=raw[resolution],
                             rule={"min_edge": rule.min_edge, "min_seconds_left": rule.min_seconds_left,
                                   "max_seconds_left": rule.max_seconds_left, "key": rule.key,
                                   "text": lab.describe(rule.key)} if rule else None)
        # For the control center: the best edge on offer right now (after the fee) against what the
        # rule needs, whether or not it is enough to bet.
        if rule and fair_up is not None:
            mc = self.main_cfg
            options = [(prob - ask - taker_fee_per_share(ask, mc.fee_rate, mc.fee_exponent), side)
                       for side, prob, ask in (("up", fair_up, self.snapshot.get("up_ask")),
                                               ("down", 1 - fair_up, self.snapshot.get("down_ask"))) if ask is not None]
            if options:
                edge, side = max(options)
                self.snapshot.update(edge=edge, edge_side=side, edge_need=rule.min_edge,
                                     # how many dollars the book offers right now with the rule's edge
                                     depth_usd=stakes.depth_now(up_asks if side == "up" else down_asks,
                                                                fair_up if side == "up" else 1 - fair_up,
                                                                rule.min_edge, mc))
        if not (self.market and fresh):
            if due:
                self.store.add_tick(**tick)
                self.last_record = now
            return
        if self.lagwatch is not None:  # (who moves first: read only, see lagwatch.py)
            self.lagwatch.observe(self.key, self.asset, self.minutes, now, cal.get("twap"), tick["up_bid"], tick["up_ask"],
                                  tick["down_bid"], tick["down_ask"], self.market_cfg.fee_rate, self.market_cfg.fee_exponent)

        # Real money, the simulation and the lab each run whatever happens to the others: a fault in
        # one (shown in the red banner) must never keep the others from trading.
        failed = None
        for part in (self._live_rules_run, self._sim_rules_run, self._run_lab):
            try:
                part(now, seconds_left, cal, raw, up_asks, down_asks, price_age, book_age, fair, fair_live)
            except Exception as e:
                failed = failed or e
            if due and part == self._live_rules_run:
                self.store.add_tick(**tick)
                self.last_record = now
        if self.xs_pos or self.xs_wait:
            try:
                self._exit_shadow(now, seconds_left, fair.get("twap"), raw, up_asks, down_asks)
            except Exception as e:  # (a measurement never stops the trading)
                if self.__dict__.get("_xs_fault") != self.window:
                    self._xs_fault = self.window
                    log.warning("Exit shadow %s: %s", self.key, e)
        if failed:
            raise failed

    def _both_scale(self, variant, mode):
        cfg = (getattr(self, "lab_cfgs", None) or {}).get(variant) if mode == "lab" else next(
            (self._rule_cfg(r) for r in self.main_rules if r.key == variant), None)
        return (cfg.stake_usd if cfg else self.cfg.stake_usd) / hedge.PAIR

    def _sim_rules_run(self, now, seconds_left, cal, raw, up_asks, down_asks, price_age, book_age, fair, fair_live):
        """Each of the simulation's rules on this tick, each on its own: one that fails is noted and the others go on
        (07.11.2026, the audit: one rule's fault stopped every rule after it on its market, every tick)."""
        first = None
        for r in self.main_rules:
            try:
                self._sim_rule(r, now, seconds_left, cal, raw, up_asks, down_asks, price_age, book_age, fair)
            except Exception as e:
                first = first or e
                self._skipped(r, "error")
        if first is not None:
            raise first

    def _sim_rule(self, r, now, seconds_left, cal, raw, up_asks, down_asks, price_age, book_age, fair):
        if lab.is_cons(r) or r.key.startswith("pair"):
            self._skipped(r, "unsupported")  # (consensus and the old pair rules: the lab's only, see _lab_only)
            return
        if lab.is_smart(r):
            if self.sim_on:
                self._smart_run(r, now, seconds_left, raw, up_asks, down_asks, price_age, book_age, "paper")
                self._smart_exit(now, seconds_left, raw, up_asks, down_asks)
            return
        if lab.is_smart_maker(r):
            if self.sim_on:
                self._smart_make(r, now, seconds_left, raw, up_asks, down_asks, price_age, book_age)
            return
        if lab.is_smart_classic(r):
            if self.sim_on:
                self._smart_run(r, now, seconds_left, raw, up_asks, down_asks, price_age, book_age, "paper", classic=True)
            return
        if lab.is_both(r):  # (a lock rule in the simulation: the lab's way, at the simulation's amount)
            if self.sim_on:
                self._both(r, now, seconds_left, fair, up_asks, down_asks, price_age, book_age, self._rule_cfg(r), mode="paper")
            return
        if lab.is_maker(r.key):
            # A maker strategy rests an order and waits for a seller, as in the lab (not a buy at
            # the offer: its min_edge is the most it pays a share, or the edge under the model).
            if self.sim_on and r.key not in self.main_done:
                self._maker(r, now, seconds_left, cal.get("twap"), raw.get("twap"), up_asks, down_asks, price_age,
                            book_age, mode="paper", stake=self._rule_cfg(r).stake_usd)
            return
        view, rview = self._view(r, fair, "fair"), self._view(r, raw, "raw")
        if view.get(lab.reading(r)) is not None:
            self._sim_bet(now, seconds_left, r, view[lab.reading(r)], rview[lab.reading(r)], up_asks, down_asks,
                          price_age, book_age)
        elif self.sim_on and r.min_seconds_left <= seconds_left <= r.max_seconds_left:
            self._skipped(r, "nodata")  # (no price reading for it now: said)

    def _live_rules_run(self, now, seconds_left, cal, raw, up_asks, down_asks, price_age, book_age, fair, fair_live):
        if self.live:
            self._live_maker_left(now)  # (orders an earlier run left in the book: out, and what was taken recorded)
            for r in self.live_rules:
                if lab.is_smart(r):
                    self._smart_run(r, now, seconds_left, raw, up_asks, down_asks, price_age, book_age, "live")
                    continue
                if lab.is_smart_maker(r) or lab.is_smart_classic(r):
                    continue  # (the simulation only)
                if lab.is_both(r):
                    continue  # (a lock rule has no real-money way yet: never an ordinary bet in its name)
                if lab.is_maker(r.key):
                    self._live_maker(r, now, seconds_left, cal, raw, up_asks, down_asks, price_age, book_age)
                    continue
                view = self._view(r, fair_live, "live")
                if lab.entry_of(r)[0] == "s":
                    self._live_stand(r, now, seconds_left, view, up_asks, down_asks)
                    continue
                if r.key in self.live_rests:  # (entry "r": refused, its bid waiting in the book)
                    self._live_rest(r, now, seconds_left, view)
                if view.get(lab.reading(r)) is not None:
                    self._live_bet(now, seconds_left, r, view[lab.reading(r)], up_asks, down_asks,
                                   plain=self._view(r, cal, "cal").get(lab.reading(r)))  # the lab's view: no mix with the market

    # A refused order (the price moved before it arrived, 01.11.2026: most of real money's) frees the round for another try,
    # a moment later, up to SMART_TRIES orders: each one only if the whole decision still holds at the price then (the
    # careful end of the edge above the fee and the slip), so a try again is never an entry it wouldn't take. The
    # simulation the same way, its refused orders included.
    # (04.11.2026, the panel: the retries chased the price, 70c, 95c, 94c in one round and then the other side at 17c; now the
    # same side only, at most twice more, never dearer than the first price seen by more than a tick, and not in the last
    # SMART_RETRY_LAST seconds, where a book that ran away doesn't come back)
    SMART_TRIES, SMART_RETRY_GAP, SMART_RETRY_LAST = 3, 2.0, 20

    def _smart_retry(self, mode, key, window, now, fill=None):
        if window != self.window:
            return False
        old = self.smart_tries.get((mode, window)) or (0, 0.0, None, None)
        n = old[0] + 1
        self.smart_tries = {k: v for k, v in self.smart_tries.items() if k[1] == window}
        side = old[2] if len(old) > 2 and old[2] else getattr(fill, "side", None)
        first = old[3] if len(old) > 3 and old[3] is not None else getattr(fill, "limit_price", None)
        self.smart_tries[(mode, window)] = (n, now, side, first)
        if n >= self.SMART_TRIES:
            return False
        entries, done = (self.live_entries, self.live_done) if mode == "live" else (self.main_entries, self.main_done)
        done.discard(key)
        entries.pop(key, None)
        return True

    # Its fix (the owner, 07.11.2026: "fix it, I really want to know if it makes money"). It was paused on 04.11.2026: it bid
    # at its careful value itself, so a fill came just when the price fell through it (the seller knew more), mostly at
    # 6-7c in the last minute. Now: MAKER_ROOM under its careful value (the price of being picked), no bid under MAKER_MIN
    # (where its chance is least sure), and none in the round's last MAKER_LAST seconds (its bid there is taken down).
    MAKER_ROOM, MAKER_MIN, MAKER_LAST = 0.03, 0.10, 60

    def _smart_make(self, rule, now, seconds_left, raw, up_asks, down_asks, price_age, book_age):
        """"החכמה · עושה שוק" in the simulation: the same chance as החכמה (smart.py's fit), entering as a maker. A resting
        bid on the side where its careful chance (less the fit's uncertainty, no fee: a maker pays none) is over the price,
        at the highest price that still pays, never crossing the offer; filled only when sellers really trade through it
        (the shares resting there before it trade first, as Polymarket's queue), at real money's delay. Moved when its
        chance moves under it, gone when the edge is; once a round, at the amount its sureness earns."""
        S = self.smart
        o = self.smart_bid
        if o and o["window"] != self.window:
            o = self.smart_bid = None
        if o and now >= o["live_at"]:
            ask = _best(up_asks if o["side"] == "up" else down_asks, min)
            if (ask is not None and ask < o["price"] - 1e-9) or o.get("traded", 0.0) >= o["queue"] + o["shares"] - 1e-9:
                self.smart_bid = None
                if self.can_open and not self.can_open("crypto", o["shares"] * o["price"], o["side"], self.window):
                    self._skipped(rule, "limits")
                    self._entered(self.main_entries, self.main_done, rule, now)
                    return
                fill = Fill(side=o["side"], fair_prob=o["fair"], best_ask=ask if ask is not None else o["price"],
                            avg_price=o["price"], shares=o["shares"], cost=o["shares"] * o["price"], fee=0.0,
                            edge=o["fair"] - o["price"], limit_price=o["price"])
                self._entered(self.main_entries, self.main_done, rule, now)
                self.smart_bids["filled"] += 1
                self.store.add_bet(now, self.asset, self.minutes, self.window, seconds_left, fill, mode="paper",
                                   variant=rule.key, price_age=price_age, book_age=book_age, fair_raw=o["raw"], stake=o["stake"])
                log.info("SMART MAKER FILL %s %s: %.1fc, %.1f shares, %.1fs left", self.key.upper(), o["side"].upper(),
                         o["price"] * 100, o["shares"], seconds_left)
                return
        if not S or not S.get("beta") or S.get("state") == "off" or not self.sim_on \
                or not (rule.min_seconds_left <= seconds_left <= rule.max_seconds_left) or rule.key in self.main_done \
                or seconds_left < self.MAKER_LAST:
            self.smart_bid = None
            return
        m = raw.get("twap")
        bids = getattr(self, "_bids", {}) or {}
        up_ask, down_ask = _best(up_asks, min), _best(down_asks, min)
        q = smart.market_p(_best(bids.get("up") or [], max), up_ask, _best(bids.get("down") or [], max), down_ask)
        if m is None or q is None:
            return
        sc = S.get("scale") or {}
        flow = sum(x for ts, x in self.flow if ts >= max(now - 60, self.window or 0))
        x = smart.features(m, q, seconds_left, self.minutes, self.volatility(), sc.get("vol"), now, flow, sc.get("flow"),
                           smart.spread_of(up_ask, down_ask), *self._smart_inputs(now, seconds_left))
        p, sd = smart.predict(S["beta"], S.get("cov"), x)
        tick = (self.market or {}).get("tick_size") or 0.01
        b = smart.bucket(self.minutes, seconds_left)
        closed = {c[2] for c in S.get("cells") or () if c[0] == self.minutes and c[1] == b} | set(S.get("live_closed") or ())
        floor = S.get("floor") or 0.0
        best = None
        for side, prob, ask in (("up", p, up_ask), ("down", 1 - p, down_ask)):
            careful = prob - smart.Z * smart.unsure(sd, S.get("u"), smart.band(ask if ask else prob))
            price = round(math.floor((careful - self.MAKER_ROOM) / tick + 1e-9) * tick, 4)  # (its cushion: MAKER_ROOM)
            if ask is not None:
                price = min(price, round(ask - tick, 4))  # (resting: never crossing into a taker's order)
            if price < max(tick, self.MAKER_MIN, floor - 1e-9) or smart.band(price) in closed:
                continue
            low = careful - price
            if low > 0 and (best is None or low > best[1]):
                best = (side, low, price, prob)
        if best is None:
            self.smart_bid = None
            return
        side, low, price, prob = best
        if o and o["side"] == side and o["price"] <= price + 1e-9:
            o.update(fair=prob, raw=m if side == "up" else 1 - m)  # (still pays where it rests: it stays, its place kept)
            return
        base = rule.stake or self.sim_stake
        stake = smart.stake_for(base, low, price, lambda pr: 0.0)
        least = max(float((self.market or {}).get("min_order_size") or 0) * 1.01 * price, 1.01)
        if stake < least <= base + 1e-9:
            stake = math.ceil(least * 100) / 100
        self.smart_bid = {"window": self.window, "side": side, "price": price, "fair": prob, "raw": m if side == "up" else 1 - m,
                          "shares": stake / price, "stake": stake, "live_at": now + self._delay(), **self._queue_at(side, price)}
        self.smart_bids["placed"] += 1

    # The smart exit, as a shadow (the owner, 02.11.2026; the panel): once its position is in, each second it asks whether
    # holding is still worth more than getting out. Holding is worth its chance plus EXIT_Z of how unsure it is (it gets
    # out only when even the optimistic end of holding is under what the book pays now); getting out is the better of
    # selling into the bids (the fee off) and buying the other side (a pair pays $1). Two readings a second apart, then
    # the order goes, meets the book at real money's delay, and is kept with what it brought (or that it found too
    # little). Nothing is sold: the round settles as it would, and the card sets the exits against holding.
    EXIT_Z, EXIT_CONFIRM, EXIT_LAST = 1.0, 1.0, 4

    def _exit_value(self, side, shares, up_asks, down_asks):
        """(what getting out brings a share, how: "sell" or "lock"), or (None, None) when the book can't take it."""
        mc = self.market_cfg
        fee = lambda p: taker_fee_per_share(p, mc.fee_rate, mc.fee_exponent)  # noqa: E731
        best = (None, None)
        left, got = shares, 0.0
        for price, size in sorted((getattr(self, "_bids", {}) or {}).get(side) or [], reverse=True):
            take = min(size, left)
            got, left = got + take * (price - fee(price)), left - take
            if left <= 1e-9:
                break
        if left <= 1e-9:
            best = (got / shares, "sell")
        left, cost = shares, 0.0
        for price, size in sorted(down_asks if side == "up" else up_asks or []):
            take = min(size, left)
            cost, left = cost + take * (price + fee(price)), left - take
            if left <= 1e-9:
                break
        if left <= 1e-9 and (best[0] is None or 1 - cost / shares > best[0]):
            best = (1 - cost / shares, "lock")
        return best

    def _smart_exit(self, now, seconds_left, raw, up_asks, down_asks):
        for x in [x for x in self.smart_exit_wait if now >= x["due"]]:
            self.smart_exit_wait.remove(x)
            v, kind = self._exit_value(x["side"], x["shares"], up_asks, down_asks)
            ok = v is not None and v >= x["hold"] - 1e-9 and x["window"] == self.window
            self.store._x("INSERT INTO smart_exits (ts, asset, minutes, window_start, mode, variant, side, shares, paid, kind,"
                          " value, seconds_left, hold, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                          (x["ts"], self.asset, self.minutes, x["window"], x["mode"], x["variant"], x["side"], x["shares"],
                           x["paid"], kind or x["kind"], v * x["shares"] if ok else None, x["seconds_left"], x["hold"],
                           "done" if ok else "missed"))
            if ok and x["mode"] == "paper" and x.get("active"):
                # (for real in the simulation, where its shadow proved it saves money: the trade closes now at what the book
                # paid, a small loss instead of a whole one; the owner, 04.11.2026: "small losses")
                self.store._x("UPDATE bets SET winner = 'sold', pnl = ? WHERE mode = 'paper' AND variant = ? AND asset = ?"
                              " AND minutes = ? AND window_start = ? AND status = 'filled' AND winner IS NULL",
                              (v * x["shares"] - x["paid"], x["variant"], self.asset, self.minutes, x["window"]))
                log.info("SMART EXIT %s %s: %.1fc a share (paid %.1fc)", self.key.upper(), x["side"].upper(), v * 100,
                         x["paid"] / x["shares"] * 100 if x["shares"] else 0)
        S = self.smart
        if not self.smart_pos or not S or not S.get("beta"):
            return
        m = raw.get("twap")
        bids = getattr(self, "_bids", {}) or {}
        up_ask, down_ask = _best(up_asks, min), _best(down_asks, min)
        q = smart.market_p(_best(bids.get("up") or [], max), up_ask, _best(bids.get("down") or [], max), down_ask)
        if m is None or q is None:
            return
        sc = S.get("scale") or {}
        flow = sum(x for ts, x in self.flow if ts >= max(now - 60, self.window or 0))
        x = smart.features(m, q, seconds_left, self.minutes, self.volatility(), sc.get("vol"), now, flow, sc.get("flow"),
                           smart.spread_of(up_ask, down_ask), *self._smart_inputs(now, seconds_left))
        p, sd = smart.predict(S["beta"], S.get("cov"), x)
        for mode, pos in self.smart_pos.items():
            if pos["window"] != self.window or pos.get("done") or seconds_left < self.EXIT_LAST or now - pos["at"] < 3:
                continue
            ps = p if pos["side"] == "up" else 1 - p
            hold = min(1.0, ps + self.EXIT_Z * smart.unsure(sd, S.get("u"), smart.band(ps)))
            v, kind = self._exit_value(pos["side"], pos["shares"], up_asks, down_asks)
            if v is None or v <= hold:
                pos["streak"] = None
                continue
            if not pos.get("streak"):
                pos["streak"] = now
            elif now - pos["streak"] >= self.EXIT_CONFIRM:
                pos["done"] = True
                self.smart_exit_wait.append({"due": now + self._delay(), "ts": now, "mode": mode, "window": self.window,
                                             "side": pos["side"], "shares": pos["shares"], "paid": pos["paid"],
                                             "variant": pos["variant"], "hold": hold, "kind": kind, "seconds_left": seconds_left,
                                             "active": bool(self.smart_exit_on)})

    # The exit's shadow on the taker rules (the owner, 23.11.2026, of Try A: "losses in large amounts, most profits
    # small"; then "build Try E in the simulation and the exit's shadow"). The files had no prices second by second, so
    # whether getting out early would have made the losses smaller could not be answered from them. From now it is
    # measured, nothing sold: once a simulation position of an EXIT_SHADOW rule is in, each second four ways of getting
    # out are asked side by side, each on its own, once a round:
    #   "smart": החכמה's exit as it is (its fit's chance plus EXIT_Z of how unsure it is, under what the book pays now),
    #            where the market has a fit;
    #   "model": the rule's own model: its chance for the side fell under what the book pays now (the entry, mirrored);
    #   "half":  a plain stop, no model: the book pays half of what was paid, or less;
    #   "third": the same at 30% of what was paid. (24.11.2026, the owner's week of recorded seconds, 257 rounds of the
    #            simulation and real money: every exit by a model, every taking of a profit and every stop at half or
    #            tighter cost money, real money's above all; the stop at 30% on the underdog alone came out ahead, +$63
    #            in the simulation and +$18 with real money, selling at about 2 cents. On best prices only, no depth: so
    #            it is measured here against the book itself.)
    # Two readings XS_CONFIRM apart, then the order goes and meets the book at real money's delay (the two model ways as
    # a sale at their price or better, a stop at whatever the book gives). Kept in smart_exits under mode "x:<way>",
    # which החכמה's own card and its switch to a real exit never read.
    XS_STOPS = {"half": 0.5, "third": 0.3}
    XS_WAYS = ("smart", "model", "half", "third")
    XS_WAIT, XS_CONFIRM = 3.0, 1.0

    def _smart_chance(self, now, seconds_left, raw, up_asks, down_asks):
        """החכמה's chance for Up on this market now and how unsure it is (p, sd), or None where it has no fit."""
        S = self.smart
        if not S or not S.get("beta"):
            return None
        m = raw.get("twap")
        bids = getattr(self, "_bids", {}) or {}
        up_ask, down_ask = _best(up_asks, min), _best(down_asks, min)
        q = smart.market_p(_best(bids.get("up") or [], max), up_ask, _best(bids.get("down") or [], max), down_ask)
        if m is None or q is None:
            return None
        sc = S.get("scale") or {}
        flow = sum(x for ts, x in self.flow if ts >= max(now - 60, self.window or 0))
        x = smart.features(m, q, seconds_left, self.minutes, self.volatility(), sc.get("vol"), now, flow, sc.get("flow"),
                           smart.spread_of(up_ask, down_ask), *self._smart_inputs(now, seconds_left))
        return smart.predict(S["beta"], S.get("cov"), x)

    def _exit_shadow(self, now, seconds_left, fair_up, raw, up_asks, down_asks):
        for x in [x for x in self.xs_wait if now >= x["due"]]:
            self.xs_wait.remove(x)
            v, kind = self._exit_value(x["side"], x["shares"], up_asks, down_asks)
            ok = v is not None and x["window"] == self.window and (x["way"] in self.XS_STOPS or v >= x["hold"] - 1e-9)
            self.store._x("INSERT INTO smart_exits (ts, asset, minutes, window_start, mode, variant, side, shares, paid, kind,"
                          " value, seconds_left, hold, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                          (x["ts"], self.asset, self.minutes, x["window"], "x:" + x["way"], x["variant"], x["side"], x["shares"],
                           x["paid"], kind or x["kind"], v * x["shares"] if ok else None, x["seconds_left"], x["hold"],
                           "done" if ok else "missed"))
        self.xs_pos = [p for p in self.xs_pos if p["window"] == self.window]
        if not self.xs_pos or seconds_left < self.EXIT_LAST:
            return
        sm, asked = None, False
        for pos in self.xs_pos:
            if now - pos["at"] < self.XS_WAIT or len(pos["done"]) == len(self.XS_WAYS):
                continue
            v, kind = self._exit_value(pos["side"], pos["shares"], up_asks, down_asks)
            if v is None:
                pos["streak"].clear()
                continue
            if not asked:
                sm, asked = self._smart_chance(now, seconds_left, raw, up_asks, down_asks), True
            paid = pos["paid"] / pos["shares"]
            hold = {way: paid * part for way, part in self.XS_STOPS.items()}
            if fair_up is not None:
                hold["model"] = fair_up if pos["side"] == "up" else 1 - fair_up
            if sm:
                ps = sm[0] if pos["side"] == "up" else 1 - sm[0]
                hold["smart"] = min(1.0, ps + self.EXIT_Z * smart.unsure(sm[1], self.smart.get("u"), smart.band(ps)))
            for way in self.XS_WAYS:
                if way in pos["done"] or way not in hold:
                    continue
                if not (v <= hold[way] if way in self.XS_STOPS else v > hold[way]):
                    pos["streak"].pop(way, None)
                    continue
                if now - pos["streak"].setdefault(way, now) >= self.XS_CONFIRM:
                    pos["done"].add(way)
                    self.xs_wait.append({"due": now + self._delay(), "ts": now, "way": way, "window": self.window, "side": pos["side"],
                                         "shares": pos["shares"], "paid": pos["paid"], "variant": pos["variant"], "hold": hold[way],
                                         "kind": kind, "seconds_left": seconds_left})

    def _smart_live_rule(self, rule):
        """Real money's own rule for החכמה on this market, when real money trades it now (else None)."""
        mine = next((r for r in self.live_rules if r.key == rule.key), None)
        try:
            if mine is None or not self.live or self.live.approval() or not self.live.trades("crypto"):
                return None
        except AttributeError:
            return None
        return mine

    def _smart_note(self, why, now, low=None):
        """The simulation's last word on החכמה here (the owner's "why no trades"), and the closest it came this hour."""
        d = self.smart_diag
        d["why"], d["at"] = why, now
        if low is not None:
            b = d.get("best")
            if not b or low > b[0] or now - b[1] > 3600:
                d["best"] = (low, now)

    def _smart_run(self, rule, now, seconds_left, raw, up_asks, down_asks, price_age, book_age, mode, classic=False):
        """"החכמה" (smart.py) on this market, in the simulation ("paper") or with real money ("live"), the same way in
        both: its chance from the fit (the market's price, our model, the weekend, the volatility, the buying flow),
        an entry only where the low end of its edge stays above the fee and what real money pays over the price seen,
        once a round, at the amount its sureness earns. Real money only where it is proven and the guard is quiet."""
        live = mode == "live"
        # (classic: החכמה הקלאסית, the simulation only, its own fit, no gate from real money and no notes of its own)
        note = ((lambda why, low=None: None) if live else
                (lambda why, low=None: self.classic_diag.update(why=why, at=now)) if classic else
                (lambda why, low=None: self._smart_note(why, now, low)))
        S = self.smart_classic if classic else self.smart
        if not S or not S.get("beta"):
            return note("nofit")
        if S.get("state") == "off":
            return note("off")
        if live and (not self.live or self.live.approval()):
            return
        # (real money enters wherever the simulation does: the owner's switching it on there is enough, proven or not (the
        # owner, 01.11.2026). Only its guard holds real money back, and a signal it holds back is shown as one real money
        # skipped, with the reason, never silence.)
        # (the simulation exactly as real money, one to one (the owner, 02.11.2026): where real money runs it, the simulation
        # takes its amount and round cap, and where its guard or a closed band holds real money back, the simulation is held
        # back too; what both would have made is kept apart as the guard's shadow, "guarded", and they learn from it)
        mirror = not classic and (live or self._smart_live_rule(rule) is not None)
        gate = None
        if mirror and S.get("alarm"):
            gate = ("החכמה: השומר עצר את השוק הזה: בסבבים האחרונים היא ניצחה בבירור פחות ממה שהמחיר דרש."
                    " מה שהיה יוצא נשמר בצד, והיא חוזרת לבד כשזה משתפר")
        if not (rule.min_seconds_left <= seconds_left <= rule.max_seconds_left):
            return note("time")
        entries, done = (self.live_entries, self.live_done) if live else (self.main_entries, self.main_done)
        if not self._due(entries, done, rule, now):
            return note("done")
        tried = self.smart_tries.get(("live" if live else "paperc" if classic else "paper", self.window))
        if tried and (now - tried[1] < self.SMART_RETRY_GAP or seconds_left < self.SMART_RETRY_LAST):
            return note("done")
        m = raw.get("twap")
        bids = getattr(self, "_bids", {}) or {}
        up_ask, down_ask = _best(up_asks, min), _best(down_asks, min)
        q = smart.market_p(_best(bids.get("up") or [], max), up_ask, _best(bids.get("down") or [], max), down_ask)
        if m is None or q is None:
            return note("nodata")
        sc = S.get("scale") or {}
        flow = sum(x for ts, x in self.flow if ts >= max(now - 60, self.window or 0))
        x = smart.features(m, q, seconds_left, self.minutes, self.volatility(), sc.get("vol"), now, flow, sc.get("flow"),
                           smart.spread_of(up_ask, down_ask), *self._smart_inputs(now, seconds_left))
        p, sd = smart.predict(S["beta"], S.get("cov"), x)
        if not live and not classic:
            self.smart_diag["votes"] = smart.votes(S["beta"], x)  # (the committee's say, for the owner's 🧠)
        u = S.get("u")
        mc = self.market_cfg
        fee = lambda pr: taker_fee_per_share(pr, mc.fee_rate, mc.fee_exponent)  # noqa: E731
        b = smart.bucket(self.minutes, seconds_left)
        slip = S.get("slip") or (0.0,) * smart.NB
        closed = {c[2] for c in S.get("cells") or () if c[0] == self.minutes and c[1] == b} | set(S.get("live_closed") or ())
        e = smart.decide(p, sd, up_ask, down_ask, fee, slip, closed, S.get("floor") or 0.0, u=u, left=seconds_left, dear=not classic)
        if not e:
            if not live:
                low = smart.best_low(p, sd, up_ask, down_ask, fee, slip, u=u)
                why = ("edge" if low is None or low <= 0 else
                       "dear" if smart.decide(p, sd, up_ask, down_ask, fee, slip, closed, S.get("floor") or 0.0, u=u) else
                       "closed" if smart.decide(p, sd, up_ask, down_ask, fee, slip, (), 0.0, u=u)
                       and smart.decide(p, sd, up_ask, down_ask, fee, slip, (), S.get("floor") or 0.0, u=u) else "floor")
                note(why, low)
            return
        side, price, prob, low, band = e
        if tried and len(tried) > 3 and ((tried[2] and side != tried[2])
                                         or (tried[3] is not None and price > tried[3] + ((self.market or {}).get("tick_size") or 0.01) + 1e-9)):
            return note("done")  # (a retry: its first side only, and never chasing the price up)
        if mirror and not gate and band in set(S.get("own_closed") or ()):
            # (its own trades in this price band clearly win less than the price asks: held back, its shadow kept, and the
            # band opens again by itself once they don't)
            B = (S.get("own") or [{}] * smart.NB)[band] if band < len(S.get("own") or ()) else {}
            gate = (f"החכמה: בטווח {smart.BANDS[band]}-{min(100, smart.BANDS[band + 1])}¢ היא מנצחת פחות ממה שהמחיר דורש"
                    + (f" ({B.get('wins')} מתוך {B.get('n')}, המחיר דרש {B.get('expect', 0):.1f})" if B.get("n") else "")
                    + ". סגור, מה שהיה יוצא נשמר בצד")
        lr = rule if live else None if classic else self._smart_live_rule(rule)
        base = (lr.stake or self.live.order_cfg(mc).stake_usd) if lr is not None else (rule.stake or self.sim_stake)
        stake = smart.stake_for(base, low, price, fee)
        if lr is not None:
            base = min(base, self.cfg.live_max_stake_usd)
            stake = min(stake, base)
        # (never under what Polymarket takes: its least shares, and a dollar of shares; grown to it within the trade's
        # amount, in the simulation as with real money: 01.11.2026, $3 bought 4.71 shares where 5 is the least)
        per = smart.cost(price, fee)
        least = max(float((self.market or {}).get("min_order_size") or 0) * 1.01 * per, 1.01 / price * per if price else 0)
        if stake < least <= base + 1e-9:
            stake = math.ceil(least * 100) / 100
        if lr is not None and not live:  # (and real money's round cap, as its order would be cut to it)
            cap = self.live.round_cap() if callable(getattr(self.live, "round_cap", None)) else None
            if cap:
                held = self.smart_paid[1] if self.smart_paid[0] == self.window else 0.0
                stake = round(min(stake, cap - held), 2)
                if stake < least - 1e-9:
                    return note("limits", low)
        # (the book walked only while the low end still pays: the chance used for it is the careful one)
        careful = prob - smart.Z * smart.unsure(sd, u, band) - (slip[band] if band < len(slip) else 0.0)
        cfg = dataclasses.replace(mc, min_edge=0.0, min_ratio=0.0, max_ratio=0.0, stake_usd=stake)
        buy = lambda c: find_bet(careful if side == "up" else 1 - careful, up_asks if side == "up" else [],  # noqa: E731
                                 down_asks if side == "down" else [], c)
        fill = buy(cfg)
        if fill is None and getattr(cfg, "full_fill_only", False):
            # (the book hasn't the whole amount at a price that still pays: as much as it has, if a dollar or more; the
            # order then asks only for that, as real money's would)
            part = buy(dataclasses.replace(cfg, full_fill_only=False))
            if part is not None and part.total_paid >= smart.MIN_STAKE:
                stake = math.floor(part.total_paid * 100) / 100
                cfg = dataclasses.replace(cfg, stake_usd=stake)
                fill = buy(cfg)
        if fill is None:
            return note("nofill", low)
        fill.fair_prob, fill.edge = prob, prob - fill.total_paid / fill.shares  # (the chance it said: what the guard checks)
        # (the edge it needs over the price it pays: the room real money may add, 01.11.2026, stops where the careful end
        # would no longer pay, so a few cents more to get in never turn an entry into one it wouldn't take)
        fill.need = smart.Z * smart.unsure(sd, u, band) + (slip[band] if band < len(slip) else 0.0)
        fill.window = self.window
        fill.ages = (price_age, book_age)
        stale = self._stale()
        if stale:  # (a price or a book a second old: no entry, with real money or in the simulation; SHARP)
            if live and self.live.trades("crypto"):
                self.live.note_skip(self.asset, self.minutes, side, self.STALE[stale])
            if not live and not classic:
                self._skipped(rule, "stale")
            return note("stale", low)
        if gate:
            if not live:
                note("guard", low)
            if self.smart_shadow != self.window:  # (once a round, whichever of the two sees it first)
                self.smart_shadow = self.window
                self._send(now, "guarded", rule.key, fill, seconds_left, price_age, book_age, m if side == "up" else 1 - m, stake)
            if live and self.live.trades("crypto"):
                self.live.note_skip(self.asset, self.minutes, side, gate)
                # (and what it would have made: the owner, 01.11.2026, "show how they would have ended, on real money's
                # conditions": the shadow above meets the book at real money's delay and price, kept apart as "guarded")
            return
        side_raw = m if side == "up" else 1 - m
        if live:
            reason = self.live.blocked("crypto", side, self.window, stake=stake)
            if reason:
                if self.live.trades("crypto"):
                    self.live.note_skip(self.asset, self.minutes, side, reason)
                return
            self._entered(entries, done, rule, now)
            self.live_sent.add((self.window, side))
            self.dispatch(self._live_orders, now, seconds_left, fill, cfg, rule, stake, 1, max(stake, base))
            return
        if self.can_open and not self.can_open("crypto", fill.total_paid, side, self.window):
            self._skipped(rule, "limits")
            return note("limits", low)
        self._entered(entries, done, rule, now)
        note("entered", low)
        if not classic:
            self.smart_paid = (self.window, (self.smart_paid[1] if self.smart_paid[0] == self.window else 0.0) + stake)
        self._send(now, "paper", rule.key, fill, seconds_left, price_age, book_age, side_raw, stake)
        log.info("SMART %s %s: chance %.1f%% (careful %.1f%%), %.1fc, %.1fs left", self.key.upper(), side.upper(),
                 prob * 100, careful * 100, price * 100, seconds_left)

    @staticmethod
    def _decide(v, p, up_asks, down_asks, cfg):
        """A rule's bet on these books (None: no bet), with the rule's own filters (its price group and
        least chance: each side on its own, the better of those that pass)."""
        if not (v.price_hi or v.min_chance):
            return Tracker._decide_plain(v, p, up_asks, down_asks, cfg)
        fills = [f for f in (Tracker._decide_plain(v, p, up_asks, [], cfg), Tracker._decide_plain(v, p, [], down_asks, cfg))
                 if f is not None and v.passes(f.avg_price, f.fair_prob)]
        return max(fills, key=lambda f: f.edge * f.shares, default=None)

    @staticmethod
    def _decide_plain(v, p, up_asks, down_asks, cfg):
        """A rule's bet on these books (None: no bet): a lottery ticket, or the usual edge rule.
        The risk/reward range in cfg applies to both."""
        if lab.is_end(v):
            fill = find_lead(p, up_asks, down_asks, v.price_lo, min(v.price_hi, lab.END_CAP), cfg)
            if fill and v.resolution == "endm" and fill.edge < 0:
                return None  # (our model gives the side less than it costs)
            return fill
        if lab.is_lead(v):
            return find_lead(p, up_asks, down_asks, lab.lead_least(v), v.min_edge, cfg)
        if lab.is_lock(v):
            return find_lock(p, up_asks, down_asks, lab.lock_least(v), v.min_edge, lab.LOCK_EDGE, cfg)
        if lab.is_lotto(v):
            fill = find_lottery(p, up_asks, down_asks, v.min_edge, lab.lotto_min_fair(v), cfg)
            if fill and not riskreward.passes_range(fill.total_paid / fill.shares, cfg.min_ratio, cfg.max_ratio):
                return None
            return fill
        return find_bet(p, up_asks, down_asks, cfg)

    def uses_futures(self):
        """Does a rule here read our model fed by the futures (gate "f")? Counted again when the rules change."""
        key = (id(self.variants), id(self.main_rules), id(self.live_rules))
        if self._uses_f[0] != key:
            rules = list(self.variants or ()) + list(self.main_rules or ()) + list(self.live_rules or ())
            self._uses_f = (key, any(getattr(v, "gate", "") == "f" for v in rules))
        return self._uses_f[1]

    def _view(self, v, view, which):
        """A rule's probabilities: our model's (`view`), or with gate "f" the one fed by the futures."""
        if getattr(v, "gate", "") == "f" and self.alt:
            return self.alt[which]
        return view

    def _feature(self, name, now):
        """The prediction study's signals now (predict.py): the coin's move over the last minute, the round's
        buying flow over the last minute, a breakout of the last 15 or 60 minutes. None: no history."""
        if name == "mom":
            back = next((p for ts, p in reversed(self.vol.samples) if ts <= now - 60), None)
            return self.price / back - 1 if back and self.price else None
        if name == "flow":
            return sum(x for ts, x in self.flow if ts >= now - 60)
        if name in ("brk15", "brk60"):
            return predict.breakout(list(self.buckets), now, 15 if name == "brk15" else 60)
        return None

    # Gate "n": a new edge only (the panel of 22.11.2026, and the owner's month of orders). A rule enters the first moment
    # it sees its edge inside its window, so an edge that already stood when the window opened is bought in the window's
    # first second. Nobody raced for that offer: the market had seen our model's price and disagreed. On the rules whose
    # window opens 120 s before the close, the orders of the window's first second: real money got in more often (73%
    # against 58%) and won 41% at 48 cents, -$160.81 on $309.85 (44 rounds), the whole month's loss on those rules; the
    # simulation -0.5 points a share (213 rounds) and the lab +0.8 (2,086) against +4.2 for the edges that came later.
    # A rule with the gate watches its edge from NEW_PRE seconds before its window, and enters a side only if the edge
    # on it was away NEW_OFF seconds at some moment since (a flicker of the book is not away).
    NEW_PRE, NEW_OFF = 10.0, 1.0

    def _new_watching(self, v, seconds_left):
        """A rule of gate "n" before its window, already watching whether its edge stands."""
        return getattr(v, "gate", "") in ("n", "nu") and v.max_seconds_left < seconds_left <= v.max_seconds_left + self.NEW_PRE

    def _new_edge(self, mode, v, fill, now):
        """One look of a gate "n" rule at its edge (fill: its decision now, or None): kept for _gate_ok."""
        if getattr(v, "gate", "") not in ("n", "nu"):
            return
        watch = self.__dict__.setdefault("_edge_watch", {})
        st = watch.get((mode, v.key))
        if st is None or st["window"] != self.window:
            st = watch[(mode, v.key)] = {"window": self.window, "off": {"up": None, "down": None}, "new": set()}
        for side in ("up", "down"):
            if fill is not None and fill.side == side:
                st["off"][side] = None
                continue
            if st["off"][side] is None:
                st["off"][side] = now
            if now - st["off"][side] >= self.NEW_OFF - 1e-9:
                st["new"].add(side)

    # Gate "nu" (23.11.2026, the study of Try A's $10 losses): gate "n" for the underdog only. The losses were cheap
    # tickets on the side that is behind (71 of the simulation's 85), and the ones bought on an edge that already stood
    # when the window opened had no edge anywhere it was looked for (the simulation's four rules -$523 on 263, real money
    # -$88 on 49); the favourite's standing edges were not shown to lose, so they stay.
    UNDERDOG = 0.5

    def _gate_ok(self, v, side, now, mode="paper", chance=None):
        """The research's gate on a rule (lab.Variant.gate): may it enter this side now? chance: ours for that side."""
        g = getattr(v, "gate", "") or ""
        if g == "nu" and chance is not None and chance >= self.UNDERDOG:
            return True
        if g in ("n", "nu"):
            st = self.__dict__.get("_edge_watch", {}).get((mode, v.key))
            return bool(st) and st["window"] == self.window and side in st["new"]
        if not g or g == "f":
            return True
        if g == "k":
            return bool(self.hot())
        if g.startswith("p"):
            x = self._feature(g[1:], now)
            return bool(x) and (x > 0) == (side == "up")
        return False

    @staticmethod
    def _due(entries, done, v, now):
        """May this rule enter (again) in this window: not done, and the gap since its last entry passed."""
        if v.key in done:
            return False
        count, last = entries.get(v.key, (0, 0.0))
        return count == 0 or now - last >= lab.ENTRY_GAP

    @staticmethod
    def _entered(entries, done, v, now):
        count = entries.get(v.key, (0, 0.0))[0] + 1
        entries[v.key] = (count, now)
        if count >= lab.entries(v):
            done.add(v.key)

    def _sim_bet(self, now, seconds_left, rule, fair_up, fair_raw, up_asks, down_asks, price_age, book_age):
        """The simulation's bet on this market, under the simulation's settings."""
        in_time = rule.min_seconds_left <= seconds_left <= rule.max_seconds_left
        if self.sim_on and self._new_watching(rule, seconds_left):  # (gate "n": its edge before its window)
            self._new_edge("paper", rule, self._decide(rule, fair_up, up_asks, down_asks, self._rule_cfg(rule)), now)
        if in_time and self.sim_on and self._due(self.main_entries, self.main_done, rule, now):
            rcfg = self._rule_cfg(rule)
            fill = self._decide(rule, fair_up, up_asks, down_asks, rcfg)
            self._new_edge("paper", rule, fill, now)
            if fill is not None and not self._gate_ok(rule, fill.side, now, chance=fill.fair_prob):
                self._skipped(rule, "gate")  # (said, never silent: 06.11.2026)
                return  # (the research's gate: not now)
            if fill is None:
                if not (lab.is_lotto(rule) or lab.is_lock(rule)):
                    self._why_not(rule, fair_up, up_asks, down_asks, rcfg)
                if (lab.is_lotto(rule) or lab.is_lock(rule) or lab.is_end(rule) or lab.is_lead(rule)) and rcfg.stake_usd > 5.0 \
                        and self._decide(rule, fair_up, up_asks, down_asks, dataclasses.replace(rcfg, stake_usd=5.0)) is not None:
                    # (these buy the whole amount or nothing: the lab's $5 would have gone in, the simulation's amount was too
                    # much for the book: said; 07.11.2026, the audit)
                    self._skipped(rule, "full")
            elif self._stale():
                self._skipped(rule, "stale")  # (a price or a book a second old: as real money, SHARP)
                fill = None
            elif self.can_open and not self.can_open("crypto", fill.total_paid, fill.side, self.window):
                self._skipped(rule, "limits")  # the owner's limits: open trades, same direction, today's losses
                fill = None
            if fill:
                self._entered(self.main_entries, self.main_done, rule, now)
                side_raw = fair_raw if fill.side == "up" else 1 - fair_raw
                # Exactly as the lab fills (lab_fill_delay): the order meets the book when it arrives.
                self._send(now, "paper", rule.key, fill, seconds_left, price_age, book_age, side_raw, rcfg.stake_usd)
                for extra in self._copies(rule, fill, up_asks if fill.side == "up" else down_asks, rcfg, self.sim_copies):
                    if self.can_open and not self.can_open("crypto", extra.total_paid):
                        break
                    self._send(now, "paper", rule.key, extra, seconds_left, price_age, book_age, side_raw, rcfg.stake_usd)
                log.info("PAPER BET %s %s: fair %.1f%%, paid %.1fc/share (+fee), edge %.1f pts, %.1fs left,"
                         " data age price %.2fs / book %.2fs", self.key.upper(), fill.side.upper(),
                         fill.fair_prob * 100, fill.avg_price * 100, fill.edge * 100, seconds_left, price_age,
                         book_age)

    # More entries into the same approved trade (the owner's "entries per trade"): each one the same
    # amount, at nearly the same price as the first (at most COPY_SLIP more a share), and only while
    # the rule's own conditions still hold. In the simulation they take the next shares of the same
    # book, as real orders would; a copy that can't be filled whole isn't taken (nor any after it).
    COPY_SLIP = 0.01

    def _copies(self, rule, fill, asks, cfg, copies):
        if copies <= 1 or lab.is_lotto(rule) or lab.is_lock(rule) or lab.is_end(rule) or rule.resolution == "twapm" or not asks:
            return []
        out, prev = [], (fill.shares, fill.cost, fill.fee)
        for j in range(2, copies + 1):
            shares, cost, fee, top = simulate_buy(asks, cfg.stake_usd * j, fill.fair_prob, cfg)
            if cost + fee < cfg.stake_usd * j * 0.999:
                break
            d_sh, d_cost, d_fee = shares - prev[0], cost - prev[1], fee - prev[2]
            if d_sh <= 0 or d_cost / d_sh > fill.avg_price + self.COPY_SLIP + 1e-9:
                break
            out.append(Fill(side=fill.side, fair_prob=fill.fair_prob, best_ask=fill.best_ask, avg_price=d_cost / d_sh,
                            shares=d_sh, cost=d_cost, fee=d_fee, edge=fill.fair_prob - (d_cost + d_fee) / d_sh, limit_price=top))
            prev = (shares, cost, fee)
        return out

    @staticmethod
    def _own_room(rule):
        """Entry "m" from the research: the cents this rule may pay over the price seen (0: real money's own room)."""
        kind, n = lab.entry_of(rule)
        return n if kind == "m" else 0

    def _live_orders(self, now, seconds_left, fill, cfg, rule, stake, copies, round_stake=None, until=None):
        """Real money: the order, then the extra entries as their own fill-or-kill orders, each
        allowed at most COPY_SLIP above the first price and never past the rule's edge."""
        # (the room, when it is on: only for the rules that buy on an edge, which bounds it; a favourite or a
        # lottery rule buys its price band, and stays at the price it saw)
        # (and "החכמה": up to where the careful end of its edge still pays, fill.need)
        plain = not (lab.is_lotto(rule) or lab.is_lock(rule) or lab.is_end(rule) or lab.is_lead(rule))
        room = ((getattr(fill, "need", None) or 0.0, 0.0, 0, "edge") if lab.is_smart(rule)
                else (rule.min_edge, rule.ratio, self._own_room(rule)))
        first = self.live.maybe_trade(now, self.asset, self.minutes, self.window, seconds_left, fill, self.market, cfg,
                                      "crypto", None, rule.key, stake, round_stake=round_stake,
                                      room=room if plain else None)
        if first == "rejected" and lab.is_smart(rule):
            self._smart_retry("live", rule.key, getattr(fill, "window", None), now, fill)
        if first == "rejected":  # (what it would have needed to go through: the book as the answer came back)
            self._fill_test({"ts": now, "mode": "live", "variant": rule.key}, fill,
                            (getattr(self, "_asks", None) or {}).get(fill.side), self.market_cfg)
        kind, n = lab.entry_of(rule)
        if first == "rejected" and kind == "r" and fill.limit_price:
            # (entry "r": refused, a bid at the price seen waits n seconds in the book: _live_rest, on the main loop)
            self.live_rests[rule.key] = {"side": fill.side, "price": round(fill.limit_price, 4), "shares": stake / fill.limit_price,
                                         "stake": stake, "until": now + n, "window": self.window}
        if first == "rejected" and kind == "i" and (until or now + n) > time.time():
            # (entry "i": refused, the intent stays open until its time, see _live_bet)
            self.live_intents[rule.key] = {"until": until or now + n, "steady": None, "window": self.window}
        if first != "filled" or copies <= 1 or lab.is_lotto(rule) or lab.is_lock(rule) or lab.is_end(rule) or rule.resolution == "twapm":
            return
        tick = (self.market or {}).get("tick_size") or 0.01
        price = fill.limit_price + self.COPY_SLIP
        while price > fill.limit_price + 1e-9:
            per = price + taker_fee_per_share(price, cfg.fee_rate, cfg.fee_exponent)
            if fill.fair_prob - per >= rule.min_edge and (not rule.ratio or 1 - per >= rule.ratio * per):
                break
            price -= tick
        price = max(price, fill.limit_price)
        extra = dataclasses.replace(fill, limit_price=round(price, 6))
        for _ in range(copies - 1):
            if self.live.maybe_trade(now, self.asset, self.minutes, self.window, seconds_left, extra, self.market, cfg,
                                     "crypto", None, rule.key, stake, copy=True, round_stake=round_stake) != "filled":
                break

    # ---------- real money's maker strategies: a real resting order, as the lab and the simulation run it ----------
    MAKER_CHECK = 2.0  # seconds between two looks at a resting order
    MAKER_RETRY = 5.0  # after Polymarket refused one (a post-only order that would have crossed, say)
    # A look at a resting order that Polymarket didn't answer (the owner, 24.11.2026, of a red "last error" on the live
    # tab: "maker check ...: Request to .../data/order/0x... was blocked by Cloudflare with status 400"): one look
    # missed is nothing, the next comes MAKER_CHECK seconds later; it is an error to show only when MAKER_FAILS looks
    # in a row got no answer. The look after a cancel is the one that counts the shares taken, so it is tried
    # MAKER_LOOKS times, MAKER_LOOK_WAIT apart, before falling back on what the look before it saw.
    MAKER_FAILS = 3
    MAKER_LOOKS = 3
    MAKER_LOOK_WAIT = 0.4
    # An order whose cancel Polymarket didn't confirm (the owner, 24.11.2026: "cancel 0xda08...: blocked by Cloudflare
    # with status 400") is not forgotten any more: it stays the rule's order, nothing new of the rule is placed, and
    # the cancel is tried again, MAKER_STUCK_WAIT later and then longer, till it is out. Only MAKER_STUCK_GRACE seconds
    # after its round ended (the book of a decided round takes nothing) is it let go, with what was seen taken recorded.
    MAKER_STUCK_WAIT = 2.0
    MAKER_STUCK_GRACE = 90.0
    MAKER_LEFT_EVERY = 15.0  # the look for orders an earlier run left resting (live.rest_left)

    def _live_maker(self, v, now, seconds_left, cal, raw, up_asks, down_asks, price_age, book_age):
        """Where the order should rest (the lab's own rule, real money's amount), then the real one
        made to match: placed, moved (cancelled and placed again), checked for sellers, cancelled when
        the rule's time is over. Once a round, like the lab. The calls to Polymarket run in the
        background (dispatch), one at a time a strategy."""
        live = self.live
        if (not live.trades("crypto") or live.approval()) or v.key in self.live_done:
            self._live_maker_drop(v.key, now)  # (real money off, or the owner approves each trade: nothing rests)
            return
        stake = min(v.stake or live.order_cfg(self.market_cfg).stake_usd, self.cfg.live_max_stake_usd)
        self._maker(v, now, seconds_left, cal.get("twap"), raw.get("twap"), up_asks, down_asks, price_age, book_age,
                    mode="live", stake=stake)
        self._live_maker_sync(v, now, seconds_left, stake)

    def _live_rest(self, v, now, seconds_left, view):
        """Entry "r" with real money: its order refused, a real bid at the price seen rests until its time, or until our
        model no longer sees the strategy's edge at it, through real money's resting orders (the makers')."""
        rest = self.live_rests.get(v.key)
        p = view.get(lab.reading(v))
        prob = None if p is None else (p if rest["side"] == "up" else 1 - p)
        if (rest["window"] != self.window or now > rest["until"] or seconds_left < 2
                or (prob is not None and prob - rest["price"] < v.min_edge - 1e-9)):
            self.live_rests.pop(v.key, None)
            self.live_maker_want.pop(v.key, None)
        elif v.key not in self.live_maker_want:
            self.live_maker_want[v.key] = {"side": rest["side"], "price": rest["price"], "fair": prob, "raw": None,
                                           "shares": rest["shares"], "live_at": now, "until": rest["until"]}
        self._live_maker_sync(v, now, seconds_left, rest["stake"])

    def _final_gate(self, rule, side, seconds_left, now):
        """The final strategy's ways with real money (what the study built for real money found): why not now, or None."""
        G = self.final_gates
        if not G or rule.key not in G["keys"]:
            return None
        for name in G.get("avoid") or ():
            lo, hi = {"0-30": (0, 30), "30-60": (30, 60), "60-120": (60, 120), "120+": (120, 1e9)}.get(name, (0, 0))
            if lo <= seconds_left < hi:
                return f"הסופית לא נכנסת ב-{name} השניות האחרונות"
        if G.get("together") and (self.window, side) in self.live_sent:
            return "הסופית: כבר נשלחה הזמנה לצד הזה בסבב (הזמנה אחת לסבב ולצד)"
        if G.get("calm"):
            H = self._ask_hist.get(side) or ()
            then = next((a for ts, a in H if ts >= now - 3.5), None)
            if H and then is not None and abs(H[-1][1] - then) >= 0.02 - 1e-9:
                return "הסופית: המחיר רץ עכשיו (נכנסים רק ברגעים רגועים)"
        return None

    def _live_stand(self, v, now, seconds_left, view, up_asks, down_asks):
        """Entry "s" with real money: at the signal, a real bid n cents under the offer, resting STAND_FOR seconds
        or until our model no longer sees the edge at it, through real money's resting orders (the makers')."""
        live = self.live
        n = lab.entry_of(v)[1]
        want = self.live_maker_want.get(v.key)
        p = view.get(lab.reading(v))
        stake = min(v.stake or live.order_cfg(self.market_cfg).stake_usd, self.cfg.live_max_stake_usd)
        # (a proof test's rule, proof.py: the first one's the exchange's least shares a bet, whatever real money's amount;
        #  the second's its own dollars a bet)
        test = self.proofs.get(v.key)
        shares = None
        if test and test.get("shares"):
            shares = max(test["shares"], float((self.market or {}).get("min_order_size") or 0))
            stake = round(shares * 1.02, 2)  # (a share costs a dollar at most)
        elif test:
            stake = test["stake"]
        if want is None:
            if (not live.trades("crypto") or live.approval() or v.key in self.live_done or p is None
                    or not (v.min_seconds_left <= seconds_left <= v.max_seconds_left)):
                if v.key in self.live_maker_have:
                    self._live_maker_drop(v.key, now)
                return
            cfg = dataclasses.replace(self.market_cfg, min_edge=v.min_edge)
            lcfg = live.order_cfg(cfg)
            lcfg = dataclasses.replace(lcfg, stake_usd=stake, min_ratio=max(lcfg.min_ratio, v.ratio))
            if test:  # (the rule as the lab measured it: no filter of real money's put on it)
                lcfg = dataclasses.replace(lcfg, min_ratio=0.0, max_ratio=0.0)
            fill = self._decide(v, p, up_asks, down_asks, lcfg)
            if fill is None or not self._gate_ok(v, fill.side, now, chance=fill.fair_prob):
                return
            bid = round(fill.best_ask - n / 100, 2)
            if bid <= 0.01:
                return
            if test:
                why = test["ok"]()  # (the day's fills and the day's stop; the test over)
                if why:
                    live.note_skip(self.asset, self.minutes, fill.side, why)
                    return
            self.live_maker_want[v.key] = {"side": fill.side, "price": bid, "fair": fill.fair_prob, "raw": None,
                                           "shares": shares if shares else stake / bid, "live_at": now,
                                           "until": now + self.STAND_FOR}
            self._entered(self.live_entries, self.live_done, v, now)  # (once a round, as the lab)
        else:
            prob = (p if want["side"] == "up" else 1 - p) if p is not None else None
            if (now > want["until"] or seconds_left < v.min_seconds_left
                    or (prob is not None and prob - want["price"] < v.min_edge - 1e-9)):
                self.live_maker_want.pop(v.key, None)  # (its time is over, or the edge is gone: cancelled)
        self._live_maker_sync(v, now, seconds_left, stake)

    def _live_maker_sync(self, v, now, seconds_left, stake):
        """The real resting order made to match where the rule wants it (live_maker_want): placed, moved
        (cancelled and placed again), checked for sellers, cancelled when not wanted any more."""
        live = self.live
        want = self.live_maker_want.get(v.key)
        job = None
        with self._maker_lock:
            have = self.live_maker_have.get(v.key)
            if have and have.get("busy"):
                return
            if have and have.get("order_id") and now < have.get("cancel_at", 0):
                return  # (its cancel wasn't confirmed: tried again in a moment, and nothing new placed meanwhile)
            if have and have.get("order_id"):
                if (not want or (want["side"], want["price"]) != (have["side"], have["price"])
                        or have["window"] != self.window):
                    have["busy"] = True  # moved or over: cancel (what sellers took by then still counts)
                    job = self._live_maker_close
                elif now - have.get("checked", 0) >= self.MAKER_CHECK:
                    have.update(busy=True, checked=now)
                    job = self._live_maker_check
        if job:
            self.dispatch(job, v.key, have, now, seconds_left)
            return
        if have and have.get("order_id"):
            return
        with self._maker_lock:
            if not want or (have and now < have.get("retry_at", 0)):
                return
            reason = live.blocked("crypto", want["side"], self.window, stake=stake, variant=v.key)
            if reason:
                live.note_skip(self.asset, self.minutes, want["side"], reason)
                return
            shares = int(want["shares"] * 100) / 100
            least = (self.market or {}).get("min_order_size") or 0
            if shares < least:
                bigger = math.ceil(least * 1.01 * 100) / 100
                if bigger * want["price"] > stake + 1e-9:
                    live.note_skip(self.asset, self.minutes, want["side"],
                                   f"פולימרקט מקבל רק מ-{least:g} מניות: ${least * want['price']:.2f}, יותר מהסכום לטרייד (${stake:g})")
                    return
                shares = bigger
            token = self.market["up_token"] if want["side"] == "up" else self.market["down_token"]
            have = {"busy": True, "side": want["side"], "price": want["price"], "shares": shares, "fair": want["fair"],
                    "token": token, "window": self.window, "stake": stake, "checked": now}
            self.live_maker_have[v.key] = have
        self.dispatch(self._live_maker_place, v.key, have, now)

    def _live_maker_place(self, key, have, now):
        oid, error = self.live.place_maker(have["token"], have["price"], have["shares"])
        with self._maker_lock:
            if oid:
                have.update(order_id=oid, busy=False, placed=now)
                late = have["window"] != self.window  # (the round ended while it was on its way)
            else:
                have.update(busy=False, order_id=None, retry_at=time.time() + self.MAKER_RETRY)
                self.live.last_error = f"{time.strftime('%H:%M:%S')} maker {key}: {error}"
                self.live.note_skip(self.asset, self.minutes, have["side"], f"פולימרקט לא קיבל את ההצעה: {error}"[:200])
                return
        try:  # (written down while it rests: a run that ends with it in the book leaves the next one its note)
            self.live.rest_note(oid, {"asset": self.asset, "minutes": self.minutes, "window": have["window"],
                                      "side": have["side"], "price": have["price"], "shares": have["shares"],
                                      "fair": have["fair"], "key": key, "stake": have["stake"], "ts": time.time()})
        except Exception as e:
            log.warning("LIVE MAKER order %s not written down: %s", oid, e)
        if late:
            self._live_maker_drop(key, now)

    def _live_maker_check(self, key, have, now, seconds_left):
        """Did sellers take any of it? Any shares taken: the rest is cancelled and the trade recorded
        (once a round, as the lab)."""
        try:
            matched, status = self.live.maker_matched(have["order_id"])
        except Exception as e:
            with self._maker_lock:
                have["busy"] = False
                have["fails"] = fails = have.get("fails", 0) + 1
            if fails >= self.MAKER_FAILS:  # (one look missed: the next is two seconds away; said only when it lasts)
                self.live.last_error = (f"{time.strftime('%H:%M:%S')} maker check {key}: {fails} looks in a row got no answer: "
                                        f"{type(e).__name__}: {e}")[:300]
            return
        have["fails"] = 0
        have["matched"] = matched  # (kept: the look after the cancel may fail, and shares taken are a real position)
        if matched > 0 or status in ("canceled", "cancelled", "matched"):
            self._live_maker_close(key, have, now, seconds_left)
            return
        with self._maker_lock:
            have["busy"] = False

    def _live_maker_close(self, key, have, now, seconds_left):
        """Cancel what still rests, then record what sellers took (if anything)."""
        oid = have.get("order_id")
        if oid:
            gone = self.live.cancel_maker(oid)
            known = have.get("matched") or 0.0  # (what the last look before the cancel saw taken)
            try:
                for i in range(self.MAKER_LOOKS):
                    try:
                        matched = max(self.live.maker_matched(oid)[0], known)
                        break
                    except Exception:
                        if i == self.MAKER_LOOKS - 1:
                            raise
                        time.sleep(self.MAKER_LOOK_WAIT)
            except Exception as e:
                # (20.11.2026: "OpenOrder response did not match expected shape" after a cancel, and the trade counted as
                # nothing taken even when the look before had seen shares taken: a real position left unrecorded)
                matched = known
                if gone:
                    self.live.last_error = (f"{time.strftime('%H:%M:%S')} maker {key} after cancel: {type(e).__name__}: {e}"
                                            f" (recorded as the look before it saw: {known:g} shares)")[:300]
            if not gone and time.time() < have["window"] + self.minutes * 60 + self.MAKER_STUCK_GRACE:
                with self._maker_lock:  # (it may still rest: kept, the cancel tried again, nothing new of the rule meanwhile)
                    have["matched"] = matched
                    have["stuck"] = n = have.get("stuck", 0) + 1
                    have["cancel_at"] = time.time() + min(self.MAKER_STUCK_WAIT * n, 15.0)
                    have["busy"] = False
                return
            if matched > 0 and not self.live.recorded(oid):
                self.live.record_maker_fill(time.time(), self.asset, self.minutes, have["window"], seconds_left,
                                            have["side"], have["price"], matched, have["fair"], oid, key, have["stake"])
                if have["window"] == self.window:
                    self.live_done.add(key)
            self.live.rest_forget(oid)  # (before it leaves the rule's hands: the look for left orders never sees it alone)
        with self._maker_lock:
            if self.live_maker_have.get(key) is have:
                self.live_maker_have.pop(key, None)

    def _live_maker_drop(self, key, now):
        with self._maker_lock:
            have = self.live_maker_have.get(key)
            if not have or have.get("busy") or not have.get("order_id") or now < have.get("cancel_at", 0):
                return
            have["busy"] = True
        self.live_maker_want.pop(key, None)
        self.dispatch(self._live_maker_close, key, have, now, 0.0)

    def _live_maker_left(self, now):
        """Orders an earlier run left resting on Polymarket (a deploy or a crash stopped it with them in the book; until
        24.11.2026 the next run knew nothing of them): each of this market's is cancelled, what sellers took of it is
        recorded as the real trade it is, and it is crossed off. One whose cancel isn't confirmed is tried again at the
        next look, till MAKER_STUCK_GRACE after its round ended."""
        if now < self.__dict__.get("_left_at", 0):
            return
        self._left_at = now + self.MAKER_LEFT_EVERY
        try:
            left = self.live.rest_left()
        except Exception:
            return
        if not isinstance(left, dict) or not left:
            return
        busy = self.__dict__.setdefault("_left_busy", set())
        with self._maker_lock:
            mine = {h.get("order_id") for h in self.live_maker_have.values()}
        for oid, o in left.items():
            if oid in mine or oid in busy or (o.get("asset"), o.get("minutes")) != (self.asset, self.minutes):
                continue
            busy.add(oid)
            self.dispatch(self._live_maker_left_one, oid, o)

    def _live_maker_left_one(self, oid, o):
        try:
            gone = self.live.cancel_maker(oid)
            matched = None
            for i in range(self.MAKER_LOOKS):
                try:
                    matched = self.live.maker_matched(oid)[0]
                    break
                except Exception:
                    time.sleep(self.MAKER_LOOK_WAIT)
            if not gone and time.time() < o["window"] + self.minutes * 60 + self.MAKER_STUCK_GRACE:
                return
            if matched and not self.live.recorded(oid):
                self.live.record_maker_fill(time.time(), self.asset, self.minutes, o["window"], 0.0, o["side"], o["price"],
                                            matched, o["fair"], oid, o["key"], o["stake"])
            if matched is None:
                self.live.last_error = (f"{time.strftime('%H:%M:%S')} maker {o.get('key')}: order {oid} was left resting by an "
                                        "earlier run and Polymarket doesn't say what was taken of it: check the wallet")[:300]
            log.warning("LIVE MAKER order %s left by an earlier run: %s, %s shares taken", oid,
                        "cancelled" if gone else "not confirmed cancelled, its round is over", matched)
            self.live.rest_forget(oid)
        except Exception as e:
            log.warning("LIVE MAKER left order %s: %s", oid, e)
        finally:
            self.__dict__.get("_left_busy", set()).discard(oid)

    def _live_bet(self, now, seconds_left, rule, fair_up, up_asks, down_asks, plain=None):
        """Real money's trade on this market: its own rule and its own settings (stake,
        risk/reward, caps). The simulation's limits, or the simulation being off, never hold it
        back or let it through. In the approval mode nothing runs here: the owner's click buys."""
        if self.live and self.live.approval():
            return
        intent = self.live_intents.get(rule.key)
        if intent is not None and (intent["window"] != self.window or now > intent["until"]
                                   or seconds_left < rule.min_seconds_left):
            self.live_intents.pop(rule.key, None)
            intent = None
        watching = self._new_watching(rule, seconds_left)  # (gate "n": its edge before its window)
        if intent is None and not watching and not (rule.min_seconds_left <= seconds_left <= rule.max_seconds_left
                                                    and self._due(self.live_entries, self.live_done, rule, now)):
            return
        cfg = dataclasses.replace(self.market_cfg, min_edge=rule.min_edge)
        lcfg = self.live.order_cfg(cfg)
        round_stake = rule.stake or lcfg.stake_usd  # this strategy's amount a round, or real money's
        lcfg = dataclasses.replace(lcfg, stake_usd=round_stake / lab.entries(rule),
                                   min_ratio=max(lcfg.min_ratio, rule.ratio))  # the rule's filter, as in the lab
        live_fill = self._decide(rule, fair_up, up_asks, down_asks, lcfg)
        self._new_edge("live", rule, live_fill, now)
        if watching:
            return
        if live_fill and not self._gate_ok(rule, live_fill.side, now, "live", live_fill.fair_prob):
            if rule.gate in ("n", "nu") and self.live.trades("crypto"):
                self.live.note_skip(self.asset, self.minutes, live_fill.side,
                                    "היתרון כבר עמד כשהחלון של הכלל נפתח: נכנסים רק על יתרון חדש")
            return  # (the research's gate: not now)
        stale = self._stale() if live_fill else None  # (a price or a book a second old: SHARP)
        if live_fill:
            live_fill.ages = getattr(self, "_ages", None)  # (kept with the order: how old its data was)
        if intent is not None:
            # Entry "i": the order refused stays open; it goes again at an offer still within the edge that
            # stayed STEADY (as the lab), until the intent's time is over.
            if not live_fill or stale or self.live.blocked("crypto", live_fill.side, self.window, stake=round_stake):
                intent["steady"] = None
                return
            if intent["steady"] is None or abs(intent["steady"][0] - live_fill.limit_price) > 1e-9:
                intent["steady"] = (live_fill.limit_price, now)
                return
            if now - intent["steady"][1] < self.STEADY - 1e-9:
                return
            self.live_intents.pop(rule.key, None)
            self.dispatch(self._live_orders, now, seconds_left, live_fill, cfg, rule, lcfg.stake_usd, 1, round_stake,
                          intent["until"])
            return
        reason = self.live.blocked("crypto", live_fill.side, self.window, stake=round_stake) if live_fill else None
        if live_fill and not reason:
            reason = self.STALE[stale] if stale else self._final_gate(rule, live_fill.side, seconds_left, now)
        if reason:
            if self.live.trades("crypto"):  # (with real money off there is nothing to explain)
                self.live.note_skip(self.asset, self.minutes, live_fill.side, reason)
        elif live_fill:
            self._entered(self.live_entries, self.live_done, rule, now)
            self.live_sent.add((self.window, live_fill.side))
            self.dispatch(self._live_orders, now, seconds_left, live_fill, cfg, rule, lcfg.stake_usd, self.live_copies,
                          round_stake)
        elif now - self._why_live_at.get(rule.key, 0.0) >= 1.0:
            # (at most once a second a rule: this runs on every book update, and the reasons are
            # the same from one update to the next)
            self._why_live_at[rule.key] = now
            if self.live.trades("crypto"):
                self._live_why_not(rule, fair_up, plain, up_asks, down_asks, lcfg)

    def _live_why_not(self, rule, fair_up, plain, up_asks, down_asks, lcfg):
        """No trade under real money's settings: when the rule would have bet without one of them
        (the lab's view), say which one held it back. No edge at all says nothing (the normal case)."""
        fill = self._decide(rule, plain, up_asks, down_asks, lcfg) if plain is not None and plain != fair_up else None
        if fill:
            self.live.note_skip(self.asset, self.minutes, fill.side,
                                "השקלול עם מחיר השוק (הגנה של הכסף האמיתי) ביטל את הפער. מכבים אותו במתג \"בדיוק כמו המעבדה\"")
            return
        loose = dataclasses.replace(lcfg, min_ratio=rule.ratio, max_ratio=0.0)
        if (lcfg.min_ratio, getattr(lcfg, "max_ratio", 0.0)) != (loose.min_ratio, 0.0):
            fill = self._decide(rule, fair_up, up_asks, down_asks, loose)
            if fill:
                self.live.note_skip(self.asset, self.minutes, fill.side,
                                    f"{fill.avg_price * 100:.0f}¢ למניה: מחוץ לטווח סיכוי / סיכון שהוגדר לכסף האמיתי")
                return
        partial = self._decide(rule, fair_up, up_asks, down_asks, dataclasses.replace(lcfg, full_fill_only=False))
        if partial and partial.total_paid < lcfg.stake_usd * 0.999:
            self.live.note_skip(self.asset, self.minutes, partial.side,
                                f"בספר ההזמנות יש רק ${partial.total_paid:.2f} במחיר טוב, פחות מ-${lcfg.stake_usd:.2f} לכניסה")

    # Why a rule with an edge didn't bet: the whole stake wasn't on offer at good prices. (No edge
    # at all is the normal case and isn't counted; a rule's own risk/reward filter is part of it.)
    def _why_not(self, rule, fair_up, up_asks, down_asks, rcfg):
        if not self.on_skip:
            return
        if self._decide(rule, fair_up, up_asks, down_asks, dataclasses.replace(rcfg, full_fill_only=False)) is not None:
            self._skipped(rule, "full")

    def _queue_at(self, side, price):
        """A new resting order's place in the queue: the shares resting at its price on that side
        already (they trade before it), and what traded there since (on_market_trade)."""
        ahead = sum(size for p, size in (getattr(self, "_bids", {}) or {}).get(side, []) if abs(p - price) < 1e-9)
        return {"queue": float(ahead), "traded": 0.0}

    def on_market_trade(self, side, price, size, taker, ts):
        """Anyone's trade in this market: a seller taking bids at our resting price or under it moves
        the lab's queue twins ("|q") forward. Every trade counts in the buying flow (gate "p flow")."""
        if size:
            self.flow.append((ts, size if (side == "up") == (taker == "BUY") else -size))
            while self.flow and self.flow[0][0] < ts - 60:
                self.flow.popleft()
            # (the both-sides brain's bids, hedge.py kind D, are met by the prints themselves: kept for its next look)
            for held in (self.both, self.sim_both):
                for pos in held.values():
                    if pos.brain and pos.bids:
                        pos.prints.append((ts, side, price, size, taker))
        if taker != "SELL":
            return
        for key, o in list(self.maker_orders.items()):
            if key.endswith("|q") and o["side"] == side and price <= o["price"] + 1e-9 and ts >= o["live_at"]:
                o["traded"] = o.get("traded", 0.0) + size
        o = self.smart_bid
        if o and o["side"] == side and price <= o["price"] + 1e-9 and ts >= o["live_at"]:
            o["traded"] = o.get("traded", 0.0) + size

    def _skipped(self, rule, reason):
        if self.on_skip:
            self.on_skip(self, rule, reason)

    def _maker(self, v, now, seconds_left, p, p_raw, up_asks, down_asks, price_age, book_age, mode="lab", stake=None):
        """A resting buy order at our own price (simulated). Filled only when a seller comes down
        through it: the best ask drops below our price (sellers took the whole level, with whoever
        was in line there before us). No taker fee. Like a real order, it rests only from
        lab_fill_delay after it was sent, and a moved order is a new one (sent again).
        The lab's (mode "lab") and the simulation's maker strategies ("paper": its amount, and the
        owner's limits checked when it fills) alike, each with its own orders."""
        sim, live = mode == "paper", mode == "live"
        orders, done = ((self.sim_maker_orders, self.main_done) if sim else (self.live_maker_want, self.live_done) if live
                        else (self.maker_orders, self.lab_done))
        stake = stake or self.cfg.stake_usd
        order = orders.get(v.key)
        asks = {"up": up_asks, "down": down_asks}
        # (real money: here only where the order should rest; Polymarket's sellers fill it, see _live_maker)
        if order and not live and now >= order["live_at"]:
            ask = _best(asks[order["side"]], min)
            # Sellers broke through it, or (by the queue, v.fill "q") the shares resting at its price
            # before it, and then its own, traded.
            queued = v.fill == "q" and order.get("traded", 0.0) >= order.get("queue", 0.0) + order["shares"] - 1e-9
            if ask is not None and ask < order["price"] - 1e-9 or queued:
                ask = ask if ask is not None else order["price"]
                price, shares = order["price"], order["shares"]
                orders.pop(v.key, None)
                if sim and self.can_open and not self.can_open("crypto", shares * price, order["side"], self.window):
                    done.add(v.key)
                    self._skipped(v, "limits")
                    return
                fill = Fill(side=order["side"], fair_prob=order["fair"], best_ask=ask, avg_price=price, shares=shares,
                            cost=shares * price, fee=0.0, edge=order["fair"] - price, limit_price=price)
                done.add(v.key)
                if sim:
                    self._entered(self.main_entries, self.main_done, v, now)
                self.store.add_bet(now, self.asset, self.minutes, self.window, seconds_left, fill, mode=mode,
                                   variant=v.key, price_age=price_age, book_age=book_age, fair_raw=order["raw"],
                                   stake=stake if sim else self.market_cfg.stake_usd)
                if sim:
                    log.info("PAPER MAKER FILL %s %s %s: %.1fc/share, %.0f shares, %.1fs left", self.key.upper(), v.key,
                             fill.side.upper(), price * 100, shares, seconds_left)
                return
        if p is None or not (v.min_seconds_left <= seconds_left <= v.max_seconds_left):
            orders.pop(v.key, None)
            return
        tick = (self.market or {}).get("tick_size") or 0.01
        if lab.is_fav(v) or lab.is_zone(v):
            # The market's leader, as a maker (no model): a resting buy on the side priced at least
            # fav_least, a tick under its offer and never above the cap (min_edge); or a zone's (the
            # maker check's finding): on the side priced in its range. It stays where it is once placed
            # (filled only if sellers come down through it). The same in the lab, the simulation and
            # real money: whatever filters it has are part of the rule itself.
            if order:
                return
            best = None
            for side, side_asks in (("up", up_asks), ("down", down_asks)):
                ask = _best(side_asks, min)
                if ask is None:
                    continue
                if lab.is_zone(v):
                    lo, hi = lab.zone_band(v)
                    price = round(ask - tick, 4)
                    if not lo - 1e-9 <= price < hi - 1e-9:
                        continue
                else:
                    if ask < lab.fav_least(v):
                        continue
                    price = round(min(v.min_edge, ask - tick), 4)
                    if price < lab.fav_least(v) - tick:
                        continue
                if best is None or ask > best[1]:
                    best = (side, ask, price)
            if best is None:
                return
            side, _, price = best
            prob = (p if side == "up" else 1 - p) if p is not None else 0.0
            raw_side = (p_raw if side == "up" else 1 - p_raw) if p_raw is not None else None
            orders[v.key] = {"side": side, "price": price, "fair": prob, "raw": raw_side,
                             "shares": stake / price, "live_at": now + self._delay(), **self._queue_at(side, price)}
            return
        if order:
            # A resting order stays where it is while it still has its edge; it doesn't chase
            # the offer down (it would never be filled). Only a fair price that moved against
            # it pulls it lower.
            prob = p if order["side"] == "up" else 1 - p
            highest = round(math.floor((prob - v.min_edge) / tick + 1e-9) * tick, 4)
            if order["price"] <= highest:
                order["fair"] = prob
                return
        best = None
        for side, prob, side_asks in (("up", p, up_asks), ("down", 1 - p, down_asks)):
            target = math.floor((prob - v.min_edge) / tick + 1e-9) * tick
            ask = _best(side_asks, min)
            if ask is not None:
                target = min(target, ask - tick)  # resting: never crossing into a taker order
            if target >= tick and (best is None or prob - target > best[1]):
                best = (side, prob - target, round(target, 4), prob)
        if best is None:
            orders.pop(v.key, None)
            return
        side, _, price, prob = best
        raw_side = p_raw if side == "up" else (1 - p_raw if p_raw is not None else None)
        if order and (order["side"], order["price"]) == (side, price):
            order.update(fair=prob, raw=raw_side)  # the same order, still resting
            return
        orders[v.key] = {"side": side, "price": price, "fair": prob, "raw": raw_side,
                         "shares": stake / price, "live_at": now + self._delay(), **self._queue_at(side, price)}

    def _run_lab(self, now, seconds_left, fair, raw, up_asks, down_asks, price_age, book_age, *_):
        if self.lab_orders:
            self._arrive(now, up_asks, down_asks)
        if self.lab_pending:
            self._pending_run(now, seconds_left, fair, up_asks, down_asks)
        if not self.variants:
            return
        best_up = _best(up_asks, min)
        best_down = _best(down_asks, min)
        mc = self.market_cfg
        cfgs = self.lab_cfgs  # read once: the engine may swap in a new set of variants
        for v in self.variants:
            if lab.is_both(v):
                self._both(v, now, seconds_left, fair, up_asks, down_asks, price_age, book_age, cfgs.get(v.key))
                continue
            if lab.is_pair(v):
                self._pair(v, now, seconds_left, fair, raw, (up_asks, down_asks), (best_up, best_down), price_age,
                           book_age, cfgs.get(v.key))
                continue
            if lab.is_maker(v.key) and v.key not in self.lab_done:
                self._maker(v, now, seconds_left, fair["twap"], raw["twap"], up_asks, down_asks, price_age, book_age)
                continue
            if lab.is_cons(v):
                self._consensus(v, now, seconds_left, fair, raw, up_asks, down_asks, price_age, book_age, cfgs.get(v.key))
                continue
            if self._new_watching(v, seconds_left) and cfgs.get(v.key) is not None:  # (gate "n": before its window)
                p = self._view(v, fair, "cal").get(lab.reading(v))
                if p is not None:
                    self._new_edge("lab", v, self._decide(v, p, up_asks, down_asks, cfgs[v.key]), now)
                continue
            if not (v.min_seconds_left <= seconds_left <= v.max_seconds_left) or not self._due(
                    self.lab_entries, self.lab_done, v, now):
                continue
            p = self._view(v, fair, "cal").get(lab.reading(v))
            if p is None:
                continue
            # Cheap check on the best prices before walking the books.
            if lab.is_end(v):
                if not any(ask is not None and v.price_lo <= ask <= min(v.price_hi, lab.END_CAP) for ask in (best_up, best_down)):
                    continue
            elif lab.is_lead(v):
                if not any(ask is not None and lab.lead_least(v) <= ask <= v.min_edge for ask in (best_up, best_down)):
                    continue
            elif lab.is_lock(v):
                if not any(ask is not None and ask <= v.min_edge and prob >= lab.lock_least(v)
                           for prob, ask in ((p, best_up), (1 - p, best_down))):
                    continue
            elif lab.is_lotto(v):
                if not any(ask is not None and ask <= v.min_edge for ask in (best_up, best_down)):
                    continue
            else:
                edges = [prob - ask - taker_fee_per_share(ask, mc.fee_rate, mc.fee_exponent)
                         for prob, ask in ((p, best_up), (1 - p, best_down)) if ask is not None]
                if not edges or max(edges) < v.min_edge:
                    self._new_edge("lab", v, None, now)
                    continue
            v_cfg = cfgs.get(v.key)
            if v_cfg is None:
                continue
            fill = self._decide(v, p, up_asks, down_asks, v_cfg)
            self._new_edge("lab", v, fill, now)
            if fill and not self._gate_ok(v, fill.side, now, "lab", fill.fair_prob):
                fill = None
            if fill:
                self._entered(self.lab_entries, self.lab_done, v, now)
                self.lab_votes.setdefault(v.key, fill.side)
                r = raw[lab.reading(v)]
                side_raw = None if r is None else (r if fill.side == "up" else 1 - r)
                self._send(now, "lab", v.key, fill, seconds_left, price_age, book_age, side_raw, v_cfg.stake_usd)
                if self.mirror and v.key in self.mirror["keys"]:
                    try:
                        self._mirror(v, now, seconds_left, p, fill.side, up_asks, down_asks)
                    except Exception as e:  # (real money's fault never stops the lab)
                        log.warning("Lab -> real money (%s %s): %s", self.key, v.key, e)

    def _mirror(self, v, now, seconds_left, p, side, up_asks, down_asks):
        """The crypto lab into real money (the owner, 30.10.2026): the moment a lab strategy at stage 2 and up enters,
        real money enters too, the same side on the same book, through real money's own way (its amount, its
        limits and protections, its daily loss): not a lab trade copied later. One entry a round and side (the
        first strategy's), or every strategy's (mirror["all"])."""
        if not self.live or any(r.key == v.key for r in self.live_rules) or lab.entry_of(v)[0] == "s":
            return  # (already real money's own strategy; a standing bid is a maker's way, not this)
        if not self.mirror["all"] and (self.window, side) in self.mirror_taken:
            return
        before = self.live_entries.get(v.key, (0, 0.0))[0]
        self._live_bet(now, seconds_left, v, p, up_asks if side == "up" else [], down_asks if side == "down" else [])
        if self.live_entries.get(v.key, (0, 0.0))[0] > before:
            self.mirror_taken.add((self.window, side))

    def _consensus(self, v, now, seconds_left, fair, raw, up_asks, down_asks, price_age, book_age, v_cfg):
        """A consensus rule (lab.CONS_RULES): the side enough of the lab's rules agreed on in this round, bought at
        no more than its cap a share, the whole amount or nothing."""
        if v_cfg is None or not (v.min_seconds_left <= seconds_left <= v.max_seconds_left) or not self._due(
                self.lab_entries, self.lab_done, v, now):
            return
        side = lab.consensus_side(v, self.lab_votes, self.good)
        p = fair.get("twap")
        if side is None or p is None:
            return
        fill = find_lottery(p, up_asks if side == "up" else [], down_asks if side == "down" else [], v.min_edge, 0.0, v_cfg)
        if fill:
            self._entered(self.lab_entries, self.lab_done, v, now)
            r = raw.get("twap")
            self._send(now, "lab", v.key, fill, seconds_left, price_age, book_age,
                       None if r is None else (r if side == "up" else 1 - r), v_cfg.stake_usd)

    def _delay(self):
        """When an order of the lab or the simulation meets the book: when a real one would (Engine.real_delay: the
        real orders' measured way, tuned to real money's own share that gets in; the owner, 30.10.2026: the lab and
        the simulation on real money's conditions exactly), or the lab's half second until it's known."""
        return self.real_delay or self.cfg.lab_fill_delay

    def _send(self, now, mode, variant, fill, seconds_left, price_age, book_age, fair_raw, stake):
        """An order of the lab or the simulation, on its way to the book like a real one: filled (or
        not) when it arrives, lab_fill_delay later (see _arrive). Both alike, so the simulation runs
        a strategy exactly as the lab measured it."""
        order = {"due": now + self._delay(), "ts": now, "mode": mode, "variant": variant, "fill": fill,
                 "seconds_left": seconds_left, "price_age": price_age, "book_age": book_age,
                 "fair_raw": fair_raw, "stake": stake}
        kind, n = _entry(variant)
        if kind == "s":  # (standing in the book instead of taking: a bid n cents under the offer seen)
            bid = round(fill.best_ask - n / 100, 2)
            if bid > 0.01:
                self.lab_pending.append({"kind": "s", "order": order, "bid": bid, "shares": (fill.cost + fill.fee) / bid,
                                         "live": now + self._delay(), "until": now + self.STAND_FOR})
            return
        # (and paying over the price seen what real money would: its room, the cents it may add to get in, never past
        # the strategy's edge: the same price real money's order would go at)
        room = self._live_room_limit(variant, fill)
        if room:
            order["room_limit"] = room
        if self._delay() > 0:
            self.lab_orders.append(order)
        else:
            self._lab_record(order, fill, "filled")

    def _live_room_limit(self, variant, fill):
        """The price real money's order would go at for this fill (LiveTrader.room_price), or None (no room)."""
        if not self.live or not getattr(fill, "limit_price", None) or fill.fair_prob is None:
            return None
        v = _rule(variant)
        if v is None or lab.is_lotto(v) or lab.is_lock(v) or lab.is_end(v) or lab.is_lead(v) or lab.is_maker(variant):
            return None
        tick = (self.market or {}).get("tick_size") or 0.01
        seen = round(round(fill.limit_price / tick) * tick, 6)
        room = (getattr(fill, "need", None) or 0.0, 0.0, 0, "edge") if lab.is_smart(v) else (v.min_edge, v.ratio, self._own_room(v))
        try:
            p = self.live.room_price(seen, fill.fair_prob, room, tick, self.market_cfg)
        except Exception:
            return None
        return p if p > seen + 1e-9 else None

    def _arrive(self, now, up_asks, down_asks):
        """The lab's and the simulation's orders that reached Polymarket by now meet the book as it is
        now: like a real money's order (fill-and-kill, since 28.10.2026), the shares at the price seen or
        better, as many as are left; none left, refused (recorded as such, so the results carry the
        orders a real one would have lost). The simulation's orders arriving together take the book one
        after the other (a rule's extra entries, as real orders would); each lab rule is its own
        experiment, on the whole book."""
        due = [o for o in self.lab_orders if o["due"] <= now]
        if not due:
            return
        self.lab_orders = [o for o in self.lab_orders if o["due"] > now]
        mc = self.market_cfg
        taken = {}  # (side, price) -> shares the simulation's orders took in this pass
        for o in due:
            f = o["fill"]
            asks = up_asks if f.side == "up" else down_asks
            sim = o.get("mode") == "paper"
            kind, n = _entry(o["variant"])
            limit = f.limit_price
            if kind == "m":  # (up to n cents over the price seen, never past the rule's edge)
                limit = self._room_limit(_rule(o["variant"]), f.fair_prob, f.limit_price, n)
            limit = max(limit, o.get("room_limit") or 0.0)  # (real money's room, as its order would have had)
            got = cost = fee = top = 0.0
            for price, size in sorted(asks or ()):
                if price > limit + 1e-9 or got >= f.shares - 1e-9 or cost >= f.cost - 1e-9:
                    break
                if sim:
                    size = max(0.0, size - taken.get((f.side, price), 0.0))
                # (never more money than the order was: a real order is so many dollars, so at a dearer price, its room,
                # it buys fewer shares. Counting the shares decided on, a $10 order that met a dearer book paid $17, and one
                # $524: 18.11.2026, from the owner's export, 3,216 of the lab's 96,000 trades paid over their stake)
                take = min(size, f.shares - got, (f.cost - cost) / price)
                if sim and take > 0:
                    taken[(f.side, price)] = taken.get((f.side, price), 0.0) + take
                got, cost, top = got + take, cost + take * price, price
                fee += take * taker_fee_per_share(price, mc.fee_rate, mc.fee_exponent)
            if got < self.LEAST_FILL:
                shadow = str(o.get("mode", "")).endswith("_real")
                if kind == "i" and not shadow:  # (the intent kept open n seconds: _pending_run)
                    self.lab_pending.append({"kind": "i", "order": o, "until": o["ts"] + n, "steady": None})
                    continue
                if kind == "r" and f.limit_price:  # (refused: a bid at the price seen waits n seconds, no fee)
                    self.lab_pending.append({"kind": "s", "order": o, "bid": f.limit_price, "shares": (f.cost + f.fee) / f.limit_price,
                                             "live": now, "until": o["ts"] + n})
                    continue
                self._lab_record(o, f, "rejected")
                if not shadow:  # (the studies of refused orders: the real ones only)
                    self._fill_test(o, f, asks, mc)
                continue
            per = (cost + fee) / got
            filled = Fill(side=f.side, fair_prob=f.fair_prob, best_ask=_best(asks, min), avg_price=cost / got, shares=got,
                          cost=cost, fee=fee, edge=f.fair_prob - per, limit_price=top, depth=getattr(f, "depth", None))
            self._lab_record(o, filled, "filled")

    STAND_FOR = 30.0  # seconds a standing bid (entry "s") rests (race.BID_FOR)
    STEADY = 1.0  # an intent buys at an offer that stayed this long (race.STEADY)

    def _per(self, price):
        mc = self.market_cfg
        return price + taker_fee_per_share(price, mc.fee_rate, mc.fee_exponent)

    def _worth(self, v, prob, price, fee=True):
        """Is a share at `price` still within the rule's edge and filters, at our model's chance `prob`?"""
        per = self._per(price) if fee else price
        return (prob - per >= v.min_edge - 1e-9 and (not v.ratio or 1 - per >= v.ratio * per - 1e-12)
                and v.passes(price, prob))

    def _room_limit(self, v, prob, seen, cents):
        """Entry "m": the highest price up to `cents` over the price seen that still keeps the rule's edge."""
        tick = (self.market or {}).get("tick_size") or 0.01
        p = round(seen + cents / 100, 4)
        while p > seen + 1e-9 and not (v and self._worth(v, prob, p)):
            p = round(p - tick, 4)
        return max(p, seen)

    def _pending_run(self, now, seconds_left, fair, up_asks, down_asks):
        """The research's entries still open: an intent buys at the first offer within the rule's edge (our model's
        chance now) that stayed STEADY; a standing bid fills when sellers go through it, and is cancelled when our
        model no longer sees the edge at it. Both end with the round or their time."""
        keep = []
        for x in self.lab_pending:
            o, f = x["order"], x["order"]["fill"]
            v = _rule(o["variant"])
            p = self._view(v, fair, "cal").get(lab.reading(v)) if v else None
            prob = None if p is None else (p if f.side == "up" else 1 - p)
            asks = up_asks if f.side == "up" else down_asks
            ask = _best(asks, min)
            if now > x["until"] or (v and seconds_left < v.min_seconds_left):
                self._lab_record(o, f, "rejected")
                continue
            if x["kind"] == "i":
                if prob is None or ask is None or not self._worth(v, prob, ask):
                    x["steady"] = None
                    keep.append(x)
                    continue
                if x["steady"] is None or abs(x["steady"][0] - ask) > 1e-9:
                    x["steady"] = (ask, now)
                if now - x["steady"][1] < self.STEADY - 1e-9:
                    keep.append(x)
                    continue
                got = cost = fee = 0.0
                for price, size in sorted(asks):
                    if price > ask + 1e-9 or got >= f.shares - 1e-9 or cost >= f.cost - 1e-9:
                        break
                    take = min(size, f.shares - got, (f.cost - cost) / price)  # (the order's dollars, as _arrive)
                    got, cost = got + take, cost + take * price
                    fee += take * (self._per(price) - price)
                if got < self.LEAST_FILL:
                    keep.append(x)
                    continue
                per = (cost + fee) / got
                self._lab_record(o, Fill(side=f.side, fair_prob=prob, best_ask=ask, avg_price=cost / got, shares=got, cost=cost,
                                         fee=fee, edge=prob - per, limit_price=ask), "filled")
            else:  # "s": a resting bid
                if now < x["live"]:
                    keep.append(x)
                    continue
                if prob is not None and not self._worth(v, prob, x["bid"], fee=False):
                    self._lab_record(o, f, "rejected")  # (cancelled: our model no longer sees the edge at it)
                    continue
                if ask is not None and ask < x["bid"] - 1e-9:
                    shares, bid = x["shares"], x["bid"]
                    self._lab_record(o, Fill(side=f.side, fair_prob=prob if prob is not None else f.fair_prob, best_ask=ask,
                                             avg_price=bid, shares=shares, cost=shares * bid, fee=0.0,
                                             edge=(prob if prob is not None else f.fair_prob) - bid, limit_price=bid), "filled")
                    continue
                keep.append(x)
        self.lab_pending = keep

    FILL_ROOM = (0.01, 0.02, 0.03, 0.05)  # the room tried on a refused order (fills.py)
    LEAST_FILL = 1.0  # shares: less left at the price is a refusal (a crumb, not a trade)

    def _fill_test(self, order, f, asks, mc):
        """A refused order: what was left at its price when it arrived, and what 1, 2, 3 and 5 cents more
        would have filled (all of it, fill-or-kill, the cheapest first) and cost."""
        try:
            levels = sorted(asks or ())
            left = sum(size for price, size in levels if price <= f.limit_price + 1e-9)
            out = []
            for room in self.FILL_ROOM:
                got = cost = fee = 0.0
                for price, size in levels:
                    if price > f.limit_price + room + 1e-9 or got >= f.shares - 1e-9:
                        break
                    take = min(size, f.shares - got)
                    got, cost = got + take, cost + take * price
                    fee += take * taker_fee_per_share(price, mc.fee_rate, mc.fee_exponent)
                out += [cost, fee] if got >= f.shares * 0.999 else [None, None]
            got, need = 0.0, 99.0  # (the price the whole order needed, then: the deepest level; 99: the book hadn't it)
            for price, size in levels:
                got += size
                if got >= f.shares * 0.999:
                    need = price
                    break
            self.store.add_fill_test((order["ts"], self.asset, self.minutes, self.window, order.get("mode", "lab"),
                                      order["variant"], f.side, f.shares, f.limit_price, left, *out, 1, need))
        except Exception as e:  # (a study's record never stops the trading)
            log.warning("Fill test: %s", e)

    def _lab_record(self, order, fill, status):
        self.store.add_bet(order["ts"], self.asset, self.minutes, self.window, order["seconds_left"], fill,
                           mode=order.get("mode", "lab"),
                           variant=order["variant"], status=status, price_age=order["price_age"],
                           book_age=order["book_age"], fair_raw=order["fair_raw"], stake=order["stake"])
        if status == "rejected" and order.get("mode") == "paper":
            self._skipped(types.SimpleNamespace(key=order["variant"]), "refused")  # (said: "why no trades" counts it)
        if status == "rejected" and order.get("mode") == "paper" and str(order["variant"]).startswith("smart|"):
            self._smart_retry("paper", order["variant"], getattr(fill, "window", None), order["ts"], fill)
        if status == "filled" and order.get("mode") in ("paper", "guarded") and str(order["variant"]).startswith("smart|") \
                and fill.shares > 0:
            self.smart_pos[order["mode"]] = {"window": self.window, "side": fill.side, "shares": fill.shares,
                                             "paid": fill.cost + fill.fee, "variant": order["variant"], "at": order["ts"]}
        if status == "filled" and order.get("mode") == "paper" and order["variant"] in EXIT_SHADOW and fill.shares > 0:
            self.xs_pos.append({"window": self.window, "side": fill.side, "shares": fill.shares, "paid": fill.cost + fill.fee,
                                "variant": order["variant"], "at": order["ts"], "done": set(), "streak": {}})

    def _recorded_twap(self, t0, t1):
        """The minute's average from the prices recorded each second (ticks), or None without them."""
        series = VolatilityEstimator(t1 - t0 + 1200)
        for ts, price in self.store._x("SELECT ts, price FROM ticks WHERE +asset = ? AND ts BETWEEN ? AND ?"
                                       " AND price > 0 ORDER BY ts", (self.asset, t0 - 600, t1)):
            series.add(ts, price)
        return series.twap(t0, t1)

    def _backfill_closes(self, start):
        """After a restart: rounds of the last two hours that closed while the bot was down (or
        just restarting) have no closing average, so their cards can't say how they ended until
        Polymarket rules. It is taken from the prices recorded until the restart."""
        L = self.cfg.twap_seconds
        try:
            missing = self.store._x("SELECT window_start FROM windows WHERE asset = ? AND minutes = ?"
                                    " AND close_twap IS NULL AND window_start >= ? AND window_start + ? <= ?",
                                    (self.asset, self.minutes, start - 7200, self.window_seconds, start))
            for (ws,) in missing:
                end = ws + self.window_seconds
                close = self._recorded_twap(end - L, end)
                if close is not None:
                    self.store.upsert_window(self.asset, self.minutes, ws, close_twap=close)
        except Exception as e:
            log.warning("Closing prices after a restart (%s): %s", self.key, e)

    BRAIN_FRESH = 1.5  # seconds: the both-sides brain bids only on a price and a book no older (hedge.py, kind D)

    def _both(self, v, now, seconds_left, fair, up_asks, down_asks, price_age, book_age, v_cfg, mode="lab"):
        """A lock rule (hedge.py), in the lab or the simulation (mode "paper", at the strategy's amount: a $25 amount
        is 25 pairs): its orders that reached the book meet it now (each fill a bet of the round), then its next
        decision."""
        if v_cfg is None:
            return
        held = self.both if mode == "lab" else self.sim_both
        pos = held.get(v.key)
        if pos is None:
            pos = held[v.key] = hedge.Pos(scale=v_cfg.stake_usd / hedge.PAIR)
        if mode == "paper" and not pos.total and not pos.takes and not pos.bids and self.can_open \
                and not self.can_open("crypto", v_cfg.stake_usd):
            return  # (the simulation's limits: a new position only with room under them)
        mc = self.market_cfg
        fee = lambda p: taker_fee_per_share(p, mc.fee_rate, mc.fee_exponent)
        asks = {"up": up_asks, "down": down_asks}
        p = fair.get("twap")
        if pos.takes or pos.bids:
            for side, got, cost, f, top, how in hedge.fills(pos, now, asks, fee):
                prob = None if p is None else (p if side == "up" else 1 - p)
                fill = Fill(side=side, fair_prob=prob, best_ask=_best(asks[side], min), avg_price=cost / got, shares=got,
                            cost=cost, fee=f, edge=None if prob is None else prob - (cost + f) / got, limit_price=top)
                self.store.add_bet(now, self.asset, self.minutes, self.window, seconds_left, fill, mode=mode, variant=v.key,
                                   price_age=price_age, book_age=book_age, stake=v_cfg.stake_usd)
        tick = (self.market or {}).get("tick_size") or 0.01
        fresh = (price_age is None or price_age <= self.BRAIN_FRESH) and (book_age is None or book_age <= self.BRAIN_FRESH)
        hedge.step(v, pos, now, seconds_left, p, asks, fee, tick, self._delay(), fresh)

    def _pair(self, v, now, seconds_left, fair, raw, asks, best, price_age, book_age, v_cfg):
        """A both-sides rule (see lab.py): the cheap side first, then the same number of shares of
        the other side once the two together cost at most the rule's target. asks: the (up, down)
        books; best: their lowest asks."""
        if v_cfg is None or v.key in self.lab_done:
            return
        books, best_ask = dict(zip(("up", "down"), asks)), dict(zip(("up", "down"), best))
        leg = self.pair_legs.get(v.key)
        if leg is None:
            if not (v.min_seconds_left <= seconds_left <= v.max_seconds_left):
                return
            shares = v_cfg.stake_usd  # each pair pays $1 a share at the close: a $10 stake is 10 pairs
            best = None
            for side in ("up", "down"):
                ask = best_ask[side]
                got = buy_shares(books[side], shares, v.min_edge, v_cfg) if ask is not None and ask <= v.min_edge else None
                if got and (best is None or got[0] + got[1] < best[1][0] + best[1][1]):
                    best = (side, got)
            if best is None:
                return
            side, got = best
            self._pair_leg(v, side, shares, got, now, seconds_left, fair, raw, books, price_age, book_age, v_cfg)
            leg = self.pair_legs[v.key] = (side, shares, (got[0] + got[1]) / shares)
        side, shares, per_share = leg
        if seconds_left < lab.PAIR_LAST:
            return
        other = "down" if side == "up" else "up"
        room = lab.pair_target(v) - per_share
        ask = best_ask[other]
        if ask is None or ask > room:
            return
        got = buy_shares(books[other], shares, room, v_cfg)
        if got:
            self._pair_leg(v, other, shares, got, now, seconds_left, fair, raw, books, price_age, book_age, v_cfg)
            self.lab_done.add(v.key)

    def _pair_leg(self, v, side, shares, got, now, seconds_left, fair, raw, books, price_age, book_age, v_cfg):
        cost, fee, top, depth = got
        p, r = fair.get("twap"), raw.get("twap")
        prob = None if p is None else (p if side == "up" else 1 - p)
        fill = Fill(side=side, fair_prob=prob, best_ask=_best(books[side], min), avg_price=cost / shares, shares=shares,
                    cost=cost, fee=fee, edge=None if prob is None else prob - (cost + fee) / shares, limit_price=top,
                    depth=depth)
        self.store.add_bet(now, self.asset, self.minutes, self.window, seconds_left, fill, mode="lab", variant=v.key,
                           price_age=price_age, book_age=book_age,
                           fair_raw=None if r is None else (r if side == "up" else 1 - r), stake=v_cfg.stake_usd)

    def _new_window(self, start, ts, price):
        L = self.cfg.twap_seconds
        if self.window is not None:
            end = self.window + self.window_seconds
            close = self.vol.twap(end - L, end)
            if close is None:  # started again just before the close: the prices recorded before that
                close = self._recorded_twap(end - L, end)
            self.store.upsert_window(self.asset, self.minutes, self.window, close_twap=close,
                                     close_point=price if ts - end < 2 else None)
        else:
            self._backfill_closes(start)
        # Opening value, both readings of the rules: the average of the minute
        # before the window, and the price at its first second. Without history
        # reaching back far enough (just started) the window is recorded, never bet on.
        self.opens = {"twap": self.vol.twap(start - L, start), "point": price if ts - start < 2 else None}
        key = (self.asset, self.minutes, start)
        # After a restart mid-window, what the previous run recorded still holds: the opening
        # values it measured, and the bets it already placed (so none is placed twice).
        stored = self.store._x("SELECT open_twap, open_point FROM windows"
                               " WHERE asset = ? AND minutes = ? AND window_start = ?", key)
        if stored:
            self.opens = {"twap": self.opens["twap"] if self.opens["twap"] is not None else stored[0][0],
                          "point": self.opens["point"] if self.opens["point"] is not None else stored[0][1]}
        prior = self.store._x("SELECT mode, variant, side, shares, cost + fee FROM bets"
                              " WHERE asset = ? AND minutes = ? AND window_start = ? ORDER BY id", key)
        # (the round that ended: its entries still open are recorded as not filled, under that round, before the window
        # moves on; the simulation's orders still on their way are said, never dropped in silence; 07.11.2026, the audit)
        for x in self.lab_pending:  # (the research's entries still open when the round ended: not filled)
            self._lab_record(x["order"], x["order"]["fill"], "rejected")
        self.lab_pending = []
        for o in self.lab_orders:  # (a round that closed before its order arrived: it never filled)
            if o.get("mode") == "paper":
                self._skipped(types.SimpleNamespace(key=o["variant"]), "late")
        self.lab_orders = []
        self.window = start
        self.main_entries, self.live_entries, self.lab_entries = {}, {}, {}
        self.main_done, self.live_done, self.lab_done = set(), set(), set()
        self.lab_votes = {}
        self.pair_legs = {}  # both-sides rule -> its first leg in this window: (side, shares, cost a share)
        self.both, self.sim_both = {}, {}
        self.live_rests, self.live_sent = {}, set()
        self.mirror_taken = {(start, side) for mode, variant, side, _, _ in prior if mode == "live"}
        for mode, variant, side, shares, paid in prior:
            if mode in ("lab", "paper") and variant.startswith("both"):  # (after a restart: the legs it bought already)
                held = self.both if mode == "lab" else self.sim_both
                pos = held.setdefault(variant, hedge.Pos(scale=self._both_scale(variant, mode)))
                if side in pos.sh and shares:
                    pos.sh[side] += shares
                    pos.paid[side] += paid or 0.0
                continue
            if mode == "lab" and variant.startswith("pair"):
                leg = self.pair_legs.get(variant)
                if leg is None and shares:
                    self.pair_legs[variant] = (side, shares, paid / shares)
                elif leg and side != leg[0]:
                    self.lab_done.add(variant)
                continue
            if mode == "lab" and side in ("up", "down"):
                self.lab_votes.setdefault(variant, side)
            entries, done = {"paper": (self.main_entries, self.main_done), "live": (self.live_entries, self.live_done),
                             "lab": (self.lab_entries, self.lab_done)}.get(mode, (None, None))
            if entries is None:
                continue
            try:
                v = lab.Variant.from_key(variant)
            except ValueError:
                done.add(variant)  # (an old real-money row, recorded before rules were)
                continue
            self._entered(entries, done, v, 0.0)
        self.maker_orders = {}  # maker variant -> its resting order in this window
        self.sim_maker_orders = {}
        self.live_maker_want = {}
        for key in list(self.live_maker_have):  # (real orders of the round that ended: cancelled, what was taken recorded)
            self._live_maker_drop(key, time.time())
        self.market = None
        self._set_market_cfg(None)
        slug = feeds.market_slug(self.cfg, self.asset, start)
        fields = {"slug": slug, "open_source": self.source_name}
        if not stored:
            fields["found"] = 0
        # Never overwrite a recorded value with an unknown one.
        fields.update({k: v for k, v in (("open_price", self.open_price), ("open_twap", self.opens["twap"]),
                                         ("open_point", self.opens["point"])) if v is not None})
        self.store.upsert_window(self.asset, self.minutes, start, **fields)
        if self.next_market and self.next_market["slug"] == slug:
            self._use_market(start, self.next_market)
            self.next_market = None
        elif self.lookup:
            self.lookup(self, start)
        else:
            self._lookup(start)

    def _lookup(self, start):
        self.last_lookup = time.time()
        slug = feeds.market_slug(self.cfg, self.asset, start)
        market = self.api.find_market(slug)
        if not market:
            log.warning("No Polymarket market found for %s (will retry)", slug)
        elif self.window == start:
            self._use_market(start, market)

    def prefetch_due(self, now):
        """Start of the next window if its market should be fetched now, else None."""
        nxt = self.window + self.window_seconds if self.window is not None else None
        if nxt is None or now - self.last_prefetch < 10:
            return None
        if self.next_market and self.next_market["slug"] == feeds.market_slug(self.cfg, self.asset, nxt):
            return None
        return nxt

    def prefetch(self, start):
        self.last_prefetch = time.time()
        market = self.api.find_market(feeds.market_slug(self.cfg, self.asset, start))
        if market:
            self.next_market = market

    def _set_market_cfg(self, market):
        fee_rate = market.get("fee_rate") if market else None
        self.market_cfg = dataclasses.replace(
            self.cfg, fee_rate=self.cfg.fee_rate if fee_rate is None else fee_rate,
            fee_exponent=market.get("fee_exponent", self.cfg.fee_exponent) if market else self.cfg.fee_exponent)
        self.lab_cfgs = {v.key: self._lab_cfg(v) for v in self.variants}
        self.main_cfg = (dataclasses.replace(self.market_cfg, min_edge=self.main_rule.min_edge,
                                             min_ratio=self.min_ratio, max_ratio=self.max_ratio,
                                             stake_usd=self.sim_stake)
                         if self.main_rule else self.market_cfg)

    def _lab_cfg(self, v):
        stake = lab.LOCK_STAKE if lab.is_lock(v) else lab.END_STAKE if lab.is_end(v) else self.market_cfg.stake_usd / lab.entries(v)  # (small: see lab.py)
        return dataclasses.replace(self.market_cfg, min_edge=v.min_edge, min_ratio=v.min_ratio, stake_usd=stake)

    def set_min_ratio(self, ratio, max_ratio=0.0):
        if (ratio, max_ratio) != (self.min_ratio, self.max_ratio):
            self.min_ratio, self.max_ratio = ratio, max_ratio
            self._set_market_cfg(self.market)

    def set_variants(self, variants):
        """Swap the lab variants (the search near winners adds and retires some)."""
        cfgs = {v.key: self._lab_cfg(v) for v in variants}
        self.lab_cfgs = {**self.lab_cfgs, **cfgs}  # a superset first, so a running pass never misses one
        self.variants = list(variants)
        self.lab_cfgs = cfgs

    def _use_market(self, start, market):
        self._set_market_cfg(market)
        self.market = market
        self.store.upsert_window(self.asset, self.minutes, start, found=1)


SETTLE_AFTER = 15  # seconds after a window closes before asking Polymarket for its winner


def settle(store, cfg, now, api=feeds, gate=None):
    """Fill in winners for finished windows (all markets, last 2 days) and settle their bets.
    gate(asset, minutes, start, slug, now): False holds a decided round back (it is published later,
    everything about it at once). Returns how many bets it settled."""
    shortest = min((cfg.window_minutes, *cfg.lab_minutes))
    settled = 0
    for asset, minutes, start, slug in store.unresolved_windows(now - shortest * 60 - SETTLE_AFTER, now - 2 * 86400):
        if start + minutes * 60 + SETTLE_AFTER > now:
            continue
        try:  # (one round that fails to answer never holds back the others: 07.11.2026, the audit)
            winner = api.market_winner(slug)
            if not winner or (gate is not None and not gate(asset, minutes, start, slug, now)):
                continue
            # (the trades first, the round's winner last: a stop between the two leaves the round still to settle, so it is
            # done again next time, never trades with no result for good)
            for bet_id, side, shares, cost, fee in store.unsettled_bets(asset, minutes, start):
                store.settle_bet(bet_id, winner, settle_pnl(side, shares, cost, fee, winner))
                settled += 1
            store.upsert_window(asset, minutes, start, winner=winner)
        except Exception as e:
            log.warning("Settling %s %s %s: %s", asset, minutes, start, e)
    # (and trades whose round has its winner but were left without a result, by a stop before this order was kept)
    # (among the trades with no result yet only, by their own small index: 19.11.2026, read without it this walked every
    # trade there is, millions, every ten seconds, up to two seconds each time under the lock the trading loop waits on)
    for bet_id, side, shares, cost, fee, winner in store._x(
            "SELECT b.id, b.side, b.shares, b.cost, b.fee, w.winner FROM bets b INDEXED BY bets_unsettled JOIN windows w"
            " ON w.asset = b.asset AND w.minutes = b.minutes AND w.window_start = b.window_start WHERE b.status = 'filled'"
            " AND b.pnl IS NULL AND b.winner IS NULL AND w.winner IN ('up', 'down') AND b.ts >= ?", (now - 2 * 86400,)):
        store.settle_bet(bet_id, winner, settle_pnl(side, shares, cost, fee, winner))
        settled += 1
    return settled


def markets_for(cfg, with_lab=True, main_markets=None):
    """(asset, minutes, is_main) for every market to follow."""
    main = set(main_markets) if main_markets is not None else {(a, cfg.window_minutes) for a in cfg.assets}
    lab_markets = {(a, m) for a in cfg.lab_assets for m in cfg.lab_minutes} if with_lab else set()
    return sorted((a, m, (a, m) in main) for a, m in main | lab_markets)


def _key(asset, minutes, variant=None):
    return f"{asset}|{minutes}" + (f"|{variant}" if variant else "")


class Engine:
    """Runs the trackers in the background and keeps the slow analysis fresh for the dashboard."""

    def __init__(self, cfg, api=feeds, env=None, streaming=True, with_lab=True):
        self.cfg, self.api, self.streaming = cfg, api, streaming
        startup.stage("db")  # (each stage of the start said, and its time logged: startup.py, 09.11.2026)
        self.store = Store(cfg.db_path)
        if streaming:
            # (the cleaning asked for the file to be made smaller: now, before anything else uses the database)
            try:
                self._shrink_again()
                done = self.store.shrink(say=lambda: startup.stage("shrink"))
                if done:
                    log.warning("Database file after the cleaning: %s", done.get("skipped") or
                                f"{done['before'] / 1e6:.0f} MB -> {done['after'] / 1e6:.0f} MB in {done['took']} s")
                    startup.stage("db")
            except Exception as e:
                log.warning("Making the database file smaller: %s", e)
        if self.store.freed:
            log.warning("Disk full at start: deleted %d files beside the database (%s)", len(self.store.freed),
                        ", ".join(self.store.freed[:5]))
        if streaming:
            # (short of room, room first: everything after this writes. At the start only the quick part, the ballast file;
            # thinning the recorded seconds waits for the minute's timer, after the bot is up: 09.11.2026, a start that
            # deleted day after day of seconds from a large database on a nearly full disk never came up)
            self._disk_tick(quick=True)
        startup.stage("results")
        try:
            self._seed_winners()
        except Exception as e:
            log.warning("Naming the winners: %s", e)
        self.live = LiveTrader(cfg, self.store, env=env)
        self.live.exact = self.lab_exact()["live"]
        self.live.round_cap = lambda: self.money()["live"]["round_cap"]["value"]
        self.live.min_price = self.price_floor
        self.pool = ThreadPoolExecutor(8, thread_name_prefix="work")
        # Real orders on threads of their own: never waiting behind the lookups and studies in the pool;
        # and a strategy's order to buy its own lane, never behind a resting order's place / move / cancel.
        self.live_pool = ThreadPoolExecutor(2, thread_name_prefix="live")
        self.taker_pool = ThreadPoolExecutor(1, thread_name_prefix="taker")
        self.with_lab = with_lab
        startup.stage("markets")
        self.trackers = []
        main = self.main_strategies()
        for asset, minutes, _ in markets_for(cfg, with_lab, [(m["asset"], m["minutes"]) for m in main]):
            market_cfg = dataclasses.replace(cfg, window_minutes=minutes)
            self.trackers.append(Tracker(
                asset, market_cfg, self.store, api=api, live=self.live,
                source_name="chainlink" if streaming else "coinbase",
                dispatch=self._dispatch if streaming else None,
                lookup=self._lookup_async if streaming else None,
                main=False, variants=self._lab_variants(asset, minutes) if with_lab else (),
                record_seconds=cfg.lab_record_seconds,
            ))
        self._apply_main(main)
        # Why the simulation's rules didn't bet when they had an edge: (ts, asset, minutes, rule, reason).
        self.skips = collections.deque(maxlen=20000)
        try:
            self._skip_days = json.loads(self.store.get_setting("skip_days") or "{}")  # (by day: _quiet_tick)
        except (TypeError, ValueError):
            self._skip_days = {}
        self._skip_seen = set()
        for t in self.trackers:
            t.on_skip = self._on_skip
        if self.store.get_setting("live_main") is None:
            # Real money starts on what the simulation runs, then moves only when the owner pushes to it.
            self.store.set_setting("live_main", json.dumps(main))
            self.store.set_setting("live_changed_at", self.store.get_setting("main_changed_at", "0"))
        self._apply_live_main(self.live_main())
        self._apply_blend_use()
        self._refresh_variant_set()
        self.calibration = {"k": 1.0, "applied": False, "samples": 0, "fitted": None,
                            "min_samples": cfg.calib_min_samples}
        self._last_explore = 0.0
        self.market_blend = {"a": 1.0, "b": 0.0, "applied": False, "windows": 0, "samples": 0,
                             "min_windows": cfg.blend_min_windows}
        self.by_asset = {}
        for t in self.trackers:
            self.by_asset.setdefault(t.asset, []).append(t)
        self.token_owner = {}
        self.prices = self.books = None
        self.exchanges = []
        self.errors = {}
        self._last_logged = {}
        self.started_at = time.time()
        self.analysis = None
        self.readiness = None
        self.lab = None
        self.lab_error = None  # the ranking's last pass, when it failed in its own process: {ts, error}
        self._calib_view, self._calib_at = None, 0.0  # the calibration's table, and when it was last counted
        self._calib_counts = {}  # the settled trades a mode, counted with it
        self._analysis_core, self._analysis_at = None, 0.0  # the analysis's part read from the recorded seconds, and when
        self.storage_view = self._json_setting("storage_last", None)  # what takes the disk's room, as last counted
        self._wallet_base, self._live_settled_at = None, 0.0  # (the last reading with no real trade open, real money's results then)
        self.research_running = False
        startup.stage("lab")
        self.stocks = stocks.StockLab(cfg, self.store) if (with_lab and cfg.stocks_lab) else None
        if self.stocks:
            self.stocks.count_since = float(self.count_since().get("stocks") or 0)
        self._restore_candidates()
        # Since when the lab fills like a real order (lab_fill_delay): only its trades prove anything.
        self.real_fills_since = float(self.store.get_setting("lab_real_fills_since") or 0) or None
        if self.real_fills_since is None and cfg.lab_fill_delay > 0:
            self.real_fills_since = time.time()
            self.store.set_setting("lab_real_fills_since", str(self.real_fills_since))
        if self.stocks:
            self.stocks.live = self.live
            if streaming:
                self.stocks.dispatch = self._dispatch
        self._apply_sim()
        startup.stage("settings")
        self.notifier = Notifier(cfg, self.store, self, env=env)
        self.health = Health(self)
        self._stop = threading.Event()
        self._learn_lock = threading.Lock()
        self._learn_queued = threading.Semaphore(1)
        self._lab_queued = threading.Semaphore(1)
        self.learning = {}
        self.stake_curve = {}
        self._mix_cache = {}  # period -> (since, when counted, the dashboard's strategy mix)
        # The market check (marketcheck.py): where the price itself is wrong. The last one is kept in the
        # database, so a restart (every deploy is one) shows it at once instead of an empty table.
        self.market_check = self._json_setting("market_check_last", None)
        # The streak study (streaks.py): do every strategy's wins and losses come in runs? Kept the same way.
        self.streaks = self._json_setting("streaks_last", None)
        self.chains = self._json_setting("chains_last", None)  # (the chains and the floor: chains.py)
        self.real_gap = self._json_setting("real_gap_last", None)  # (what real money gets of what the lab measures: realgap.py)
        self.smart = self._json_setting("smart_last", None)  # ("החכמה": its last fit and walk-forward check, smart.py)
        # (the heavy checks in processes of their own, one at a time: 04.11.2026, the smart check beside the lab's count and
        # the 90-day studies ran the server out of memory and it restarted 103 times in a day)
        self._heavy = threading.Lock()
        started = self.store.get_setting("smart_started")
        status = self._json_setting("smart_status", {}) or {}
        if started:
            # (a check that started and never ended: the server went down during it. Said, counted, and the next waits
            # its ten minutes instead of starting at once into the same fall)
            self.store.set_setting("smart_started", "")
            self.smart = dict(self.smart or {}, ts=time.time(), fails=int(status.get("fails") or 0) + 1,
                              error="הבדיקה הקודמת לא הסתיימה: השרת עלה מחדש באמצעה (כנראה נגמר הזיכרון)")
            self.store.set_setting("smart_status", json.dumps({"fails": self.smart["fails"], "error": self.smart["error"]}))
        elif status.get("fails") and self.smart is not None:
            self.smart = dict(self.smart, fails=status["fails"], error=status.get("error"))
        self._smart_alarm = set(tuple(k) for k in self._json_setting("smart_alarm", []))
        # Predicting the move (predict.py): each decided round's readings kept for good, studied again often.
        self.predict = self._json_setting("predict_last", None)
        # Why orders don't go through, and whether 1-2 cents of room would pay (fills.py).
        self.fills = self._json_setting("fills_last", None)
        R = self.room_status()
        self.live.room = 0 if R.get("stopped") else int(R.get("cents") or 0)  # (the room as it was decided last)
        C = self.cheap_room_status()
        self.live.cheap_room = 0 if C.get("off") or C.get("stopped") else self.CHEAP_ROOM
        FF = self.fill_first_status()
        self.live.fill_room = None if FF.get("off") or FF.get("stopped") else (FF.get("bands") or {}, min(FF.get("default") or self.fill_cap(), self.fill_cap()))
        # Who moves first (lagwatch.py): Polymarket's prices after a jump of the price itself, and the
        # other coins'. Its events are kept in the database every few minutes.
        self.lagwatch = LagWatch(self._json_setting("lagwatch_events", []))
        # The race for the shares (race.py, lead.py, wallets.py: the panels of 29.10.2026), kept the same way.
        self.leads = lead.LeadWatch(self._json_setting("lead_events", []))
        self.race = self._json_setting("race_last", None)
        self.both_replay = self._json_setting("both_last", None)
        self.livefit = self._json_setting("livefit_last", None)
        self.wallets = self._json_setting("wallets_last", None)
        self.hot_now = False
        for t in self.trackers:
            t.lagwatch = None  # (who moves first: no longer measured on every book change, see start())
            t.hot = lambda: self.hot_now
        # The stocks area (equity.py): its own thread, and its own database file next to this one, so
        # nothing there ever writes to Polymarket's data.
        startup.stage("atlas")
        eq_store = EquityStore(os.path.join(os.path.dirname(cfg.db_path) or ".", "equity.sqlite"))
        move_out_of(self.store, eq_store)
        self.equities = Equities(eq_store)
        self.atlas = Atlas(self.equities)  # Atlas, the stocks bot (atlas.py): its simulation, brain, news and reviews
        # The two paper tests (papertests.py: the maker and the ladder, never trading; 17.11.2026): their own file
        self.papertests = papertests.open_at(os.path.dirname(cfg.db_path) or ".")
        # (1.507) AI launches from the labs' own pages, in the shadow: a mail on a new qualifying model, and the price's
        #  reaction measured (aiscan.py; never trades)
        from .aiscan import AIScan
        from .notify import _shell
        self.aiscan = AIScan(self.papertests, mail=lambda subject, body: self.notifier.send(subject, _shell(subject, body, None, subject)))
        self.notifier.atlas_mail = AtlasMail(self.notifier, self.atlas)  # its mails, on the notifier's loop
        from .mail_center import MailCenter
        self.notifier.center = MailCenter(self.notifier)  # (1.573: only the owner's four kinds of mail; mail_center.py)
        self.papertests.arbx.mail = self.notifier.alert  # (1.534: 💠 Neon's kill switch and its move to real money, mailed)
        # (1.535: 💠 Neon, strategy 2: FairBot, the crypto threshold markets at their fair value; paper unless the owner
        #  switches it to real money; its own file)
        from .fairbot import FairBot
        self.fairbot = FairBot(os.path.join(os.path.dirname(cfg.db_path) or ".", "fairbot.sqlite"), trader=self.live,
                               mail=self.notifier.alert)
        self._trade_buf = []  # the markets' trades waiting to be written (_flush_trades)
        self.trade_side_check = {k: 0 for k in ("BUY", "BUY_above", "BUY_below", "SELL", "SELL_above", "SELL_below")}
        self.rr_research = {}
        startup.stage("money")
        self._migrate_money()
        self._owner_amounts_once()
        self._filters_into_strategies_once()
        self._panels_once()
        for once in (self._try_b_once, self._try_c_once, self._try_d_once, self._try_e_once, self._b_eth_once,
                     self._honest_once):
            try:
                once()
            except Exception as e:
                log.warning("Try B / C: %s", e)
        self._apply_money()

    def start(self):
        if self.streaming:
            # The order's thread waits for Python's lock at most 1 ms behind another thread, not 5; and
            # everything loaded so far (settings, markets, the lab's rules) is left out of the garbage
            # collector's full passes, which otherwise stop every thread to walk it all again.
            sys.setswitchinterval(0.001)
            self.store.ticks_later = True  # (the trading loop never waits for the database to record a second)
            # (19.11.2026, the heart of the system: 35 full passes of the collector an hour, up to 374 ms each with every
            # thread stopped. The full pass no longer comes by the count of objects: once an hour (_gc_tick), and what
            # lived through it is set aside, so the next one walks only what is new)
            gc.set_threshold(2000, 20, 1_000_000)
            gc.freeze()
            self.health.watch_gc()
        if self.streaming and self.cfg.equities:
            self.equities.start(self._stop)
            self.atlas.start(self._stop)
        threading.Thread(target=self._stream_thread if self.streaming else self._rest_loop, daemon=True,
                         name="engine").start()
        # (19.11.2026, the heart of the system: this feed alone took 13% of the one processor, hundreds of messages a
        # second read for a measurement, while the trading loop had 16%. With the lab closed it runs only when a rule
        # reads it: gate "f")
        if self.streaming and self.cfg.exchange_feeds and (
                not self.lab_closed() or any(t.uses_futures() for t in self.trackers)):
            threading.Thread(target=self._lead_thread, daemon=True, name="lead-feed").start()
        if self.streaming:
            # (read only: public books, prints and Deribit's options; real orders only for a winner the owner switched to them)
            self.papertests.trader = self.live
            self.papertests.on_job = self.health.job
            self.papertests.start(self._stop)
            threading.Thread(target=self.aiscan.loop, args=(self._stop,), daemon=True, name="aiscan").start()
            threading.Thread(target=self.fairbot.loop, args=(self._stop,), daemon=True, name="fairbot").start()
        # Learning runs the moment trades are settled (_settle); these timers are only the fallback.
        self._apply_final()  # (the final strategy's ways with real money, if the owner applied it)
        existing = bool(self.store.get_setting("smart_added"))  # (a system that ran before this start, not a new one)
        self.add_two_sided()  # ("ניצחון דו צדדי" into the simulation, once)
        self.add_smart()  # ("החכמה" into the simulation, and paused into real money, once)
        self.add_smart_maker()  # ("החכמה · עושה שוק" into the simulation, once)
        self.add_smart_coins()  # (החכמה on every recorded coin, once)
        self.pause_smart_maker()  # (the maker paused in the simulation, once: the panel, 04.11.2026)
        self.resume_smart_maker()  # (and back, once, with its fix: the owner, 07.11.2026)
        self.add_smart_classic()  # (החכמה הקלאסית beside החכמה in the simulation, once: the panel, 04.11.2026)
        self.tidy_strategies(existing)  # (order, once: the owner, 18.11.2026)
        self.add_brain()  # (the both-sides brain into the simulation, once: the owner, 19.11.2026)
        if self.close_lab() and self.with_lab:  # (the experiments lab closed, once: the owner, 19.11.2026)
            self._refresh_lab_variants()
        # (the owner, 31.10.2026: "one strategy, and throw out all the research hub's squares". What trading needs stays:
        # the settling, the wallet, the lab, calibration, real money's delay, the fill studies and their room
        # (_predict_tick), real money's facts (_livefit_tick), the floor (_chains_tick), the lock guard, and החכמה's own
        # study. The studies that were only a card are no longer run: the market and maker checks, who moves first,
        # the streaks, the race and the wallets, the clones, the lock replay and the bridge into the lab.)
        for seconds, fn in ((10, self._settle), (60, self._lab_tick), (300, self._analysis_tick),
                            (300, self._daily), (5, self.notifier.tick), (30, self._refresh_wallet),
                            (60, self.health.check), (120, self._predict_tick), (300, self._ping), (self.AUTO_COPY_GAP, self._auto_copy_tick), (5, self._warm_live),
                            (5, self._flush_trades), (300, self._livefit_tick), (60, self._disk_tick), (600, self._real_tick),
                            (300, self._save_leads), (1, self._guard_tick), (300, self._chains_tick), (300, self._smart_tick),
                            (600, self._real_gap_tick),
                            # (the streaks' gate, "k": its timer went with the research cards on 31.10.2026 and the strategies
                            # with that gate stood still for a week, 06.11.2026; it gates trades, so it runs)
                            (60, self._hot_tick),
                            # (the week's quiet strategies taken out, once a day; and the skips' week kept: 08.11.2026)
                            (3600, self._quiet_tick),
                            # (the weekly cleaning, on Saturday: the lab's old trades into the archive: 09.11.2026)
                            (3600, self._archive_tick), (3600, self._gc_tick), (900, self._storage_tick),
                            (self.TRIM_EVERY, self._trim_tick)):
            threading.Thread(target=self._every, args=(seconds, fn), daemon=True, name=fn.__name__).start()
        if self.stocks:
            for seconds, fn in ((300, self.stocks.refresh_markets), (60, self.stocks.settle)):
                threading.Thread(target=self._every, args=(seconds, fn), daemon=True, name=fn.__name__).start()

    def stop(self):
        self._stop.set()

    def _every(self, seconds, fn):
        while not self._stop.is_set():
            began = time.time()
            try:
                fn()
            except Exception as e:
                log.warning("%s: %s", fn.__name__, e)
            self.health.job(fn.__name__, began, time.time() - began)
            self._stop.wait(seconds)

    # One moment for a round's result (the owner, 28.10.2026): its trades settle, their P&L counts, the close mail goes
    # and the wallet shown changes, all together. And that moment is the one Polymarket decides the round (the owner,
    # 19.11.2026: "the moment the profit and loss show, everything updates by them, at once; even if the wallet has to be
    # put right afterwards"): no more waiting, up to ten minutes, for Polymarket's wallet to show the round resolved.
    # The wallet shown then is the last reading taken with no real trade open, moved by the results counted since; the
    # next reading taken with nothing open (and WALLET_SETTLE after the last result, so Polymarket has it) is the truth
    # again and replaces it.
    WALLET_SETTLE = 90

    def _live_waiting(self):
        return self.store._x("SELECT COUNT(*) FROM bets WHERE mode = 'live' AND status = 'filled' AND pnl IS NULL")[0][0]

    def _live_pnl_sum(self):
        return self.store._x("SELECT COALESCE(SUM(pnl), 0) FROM bets INDEXED BY bets_live WHERE mode = 'live'"
                             " AND status = 'filled' AND pnl IS NOT NULL")[0][0]

    def _wallet_show(self, now=None):
        """What the page and the mails show as the wallet, from the last reading and the results counted since."""
        now = now or time.time()
        W = self.live.wallet
        good = bool(W) and not W.get("error") and W.get("total") is not None
        if good and not self._live_waiting() and now - self._live_settled_at >= self.WALLET_SETTLE:
            self._wallet_base = (W, self._live_pnl_sum())  # (nothing open, nothing just decided: Polymarket's own count)
            self.live.wallet_shown = W
            return
        if self._wallet_base is None:
            if W and (good or self.live.wallet_shown is None):
                self.live.wallet_shown = W  # (no such reading yet in this run: the reading as it is)
            return
        reading, at = self._wallet_base
        moved = self._live_pnl_sum() - at
        if abs(moved) < 0.005:
            self.live.wallet_shown = reading
        else:
            self.live.wallet_shown = {"ts": now, "total": reading["total"] + moved, "cash": None, "positions": None,
                                      "estimated": True, "moved": moved, "read_at": reading.get("ts"), "error": None}

    def _settle(self):
        now = time.time()
        before = self._live_waiting() if self.live.configured() else 0
        n = settle(self.store, self.cfg, now, api=self.api)
        self.learning["settle"] = {"ts": now, "bets": n}
        if n:
            if before and self._live_waiting() < before:  # (a real trade got its result: the wallet shown moves with it, now)
                self._live_settled_at = now
                self._wallet_show(now)
            self.learning["last_settled"] = {"ts": now, "bets": n}
            cache = self.__dict__.get("state_cache")
            if cache is not None:
                cache.touch()  # (the page shows the result at its next look, not at the cache's next turn)
            self.learn_now("settle")
            try:
                self.notifier.tick()  # (the close mail now, with the card and the wallet)
            except Exception as e:
                log.warning("Close mail: %s", e)

    def _gc_tick(self):
        """Once an hour on the running server: the collector's full pass, and what survived set aside (see start())."""
        if not self.streaming or time.time() - self.started_at < 600:
            return None
        n = gc.collect()
        gc.freeze()
        return n

    TRIM_EVERY = 300
    trimmed = None  # the last giving back: {"ts", "before", "after", "ms"}

    def _trim_tick(self):
        """Every five minutes on the running server: the memory the C library holds free goes back to the machine
        (Health.trim), so what the bot takes for a moment doesn't stay taken."""
        if not self.streaming:
            return None
        out = self.health.trim()
        if out:
            self.trimmed = out
        return out

    def _refresh_wallet(self):
        """Every half minute: the wallet read, and what is shown worked out again (_wallet_show)."""
        self.live.refresh_wallet()
        self._wallet_show()

    # Learning: everything the brain knows is recomputed from all the data the moment new trades
    # are settled (and on a timer as a fallback). One run at a time; a request while one runs
    # queues exactly one more, so the newest trades are always learned from.
    LEARN_GAP = 60  # seconds: settlements come every few seconds, a learning pass takes a few
    LAB_GAP = 180  # seconds: the lab's table (tens of seconds of the processor over millions of trades)

    def learn_now(self, reason):
        if not self._learn_queued.acquire(blocking=False):
            return  # one is already waiting and will see these trades too
        threading.Thread(target=self._learn, args=(reason,), daemon=True, name="learn").start()

    def _learn(self, reason):
        # At most one pass a minute: one waiting here sees every trade settled meanwhile.
        wait = self.LEARN_GAP - (time.time() - getattr(self, "_learned_at", 0.0)) if self.streaming else 0
        if wait > 0:
            time.sleep(wait)
        with self._learn_lock:
            self._learned_at = time.time()
            self._learn_queued.release()
            started = time.time()
            # (the lab's table is a pass over every lab trade: at most once in LAB_GAP, by the tick too)
            lab_due = not self.streaming or time.time() - getattr(self, "_lab_at", 0.0) >= self.LAB_GAP
            for fn in (self.refresh_analysis, self.refresh_lab) if lab_due else (self.refresh_analysis,):
                try:
                    fn()
                except Exception as e:
                    log.warning("%s: %s", fn.__name__, e)
            self.learning["learned"] = {"ts": time.time(), "took": time.time() - started, "reason": reason}
            self.health.job("learn", started, time.time() - started)

    def _on_trade(self, token, ts, price, size, taker):
        """A trade in one of the markets followed (anyone's), for the maker check: kept in memory,
        written every few seconds (marketcheck.maker_study)."""
        # Checking our reading of Polymarket's "side" (the taker's: who took the price): a taker's buy
        # prints at the offer, above the middle of the book. Counted, and shown with the check.
        book = self.books.books.get(token) if self.books else None
        if book and book["bids"] and book["asks"] and taker in ("BUY", "SELL"):
            mid = (max(book["bids"]) + min(book["asks"])) / 2
            c = self.trade_side_check
            c[taker] += 1
            c[taker + "_above"] += price > mid + 1e-9
            c[taker + "_below"] += price < mid - 1e-9
        for t in self.trackers:
            m = t.market
            if m and token in (m.get("up_token"), m.get("down_token")) and t.window is not None:
                side = "up" if token == m["up_token"] else "down"
                self._trade_buf.append((ts, t.asset, t.minutes, t.window, side, price, size, taker, t.window + t.window_seconds - ts))
                t.on_market_trade(side, price, size, taker, ts)
                return

    def _flush_trades(self):
        rows, self._trade_buf = self._trade_buf, []
        self.store.add_trades(rows)
        self.store.flush_ticks()  # (the recorded seconds the trading loop left for here)

    def _save_lagwatch(self):
        self.store.set_setting("lagwatch_events", json.dumps(self.lagwatch.events()))

    # ---------- the race for the shares (the owner's request and the panels of 29.10.2026) ----------
    RACE_EVERY = 1800  # seconds between two studies of A-D (in a process of their own)
    WALLETS_EVERY = 6 * 3600

    # Gate "k" (the streaks): the lab's trades that closed over the study's best lookback, winning (20 at least).
    HOT_LEAST = 20

    def _hot_tick(self, now=None):
        now = now or time.time()
        L = (self.streaks or {}).get("best") or self.STREAK_LOOKBACKS[1]
        n, pnl = self.store._x("SELECT COUNT(*), COALESCE(SUM(pnl), 0) FROM bets WHERE mode = 'lab' AND pnl IS NOT NULL"
                               " AND ts >= ? AND window_start + minutes * 60 >= ?", (now - L - 3600, now - L))[0]
        self.hot_now = n >= self.HOT_LEAST and pnl > 0
        return self.hot_now

    def _on_futures(self, source, asset, ts, price):
        """Experiment E's feed (its own thread): measured always; into our model's other view (gate "f") on the
        main loop, only while a rule reads it."""
        self.leads.add(source, asset, price)
        loop = getattr(self, "_loop", None)
        if loop is not None and any(t.uses_futures() for t in self.by_asset.get(asset, ())):
            loop.call_soon_threadsafe(self._fut_to_trackers, asset, ts, price)

    def _fut_to_trackers(self, asset, ts, price):
        for t in self.by_asset.get(asset, ()):
            t.on_fast(ts, price, "binance_fut")

    def _save_leads(self):
        self.store.set_setting("lead_events", json.dumps(self.leads.dump()[-lead.KEEP:]))

    # Real conditions (the owner, 30.10.2026: the simulation made money steadily, real money didn't): every
    # simulation order (and every crypto lab strategy's) has a shadow that meets the book when a real order would.
    # The delay starts at the real orders' measured way to the book (never under the lab's), and is tuned every ten
    # minutes until the shadows get into as many of their orders as real money got into its own over the last day:
    # what stands between the two is not only the way to the book but also how late our view of the book is.
    REAL_STEP, REAL_MAX, REAL_NEED, REAL_OVER = 0.25, 5.0, 20, 2.0

    def drop_view(self, cut=None):
        """Why we stopped making money (the owner, 31.10.2026): every starred strategy's simulated trades before and
        after a cut (by default the moment the simulation began trading on real money's conditions), and why."""
        keys = []
        for k in self.starred():
            a, m, v = k.split("|", 2)
            keys.append((a, int(m), v))
        cut = float(cut) if cut else self.cond_since()
        fee = lambda p: taker_fee_per_share(p, self.cfg.fee_rate, self.cfg.fee_exponent)
        db = connect(self.cfg.db_path)
        try:
            return dict(drop.study(db, keys, cut, fee, self.strategy_names(), time.time()), starred=len(keys))
        finally:
            db.close()

    def cond_since(self):
        """When the lab and the simulation began running on real money's conditions (1.246; kept once)."""
        v = self.store.get_setting("real_conditions_since")
        if not v:
            v = str(time.time())
            self.store.set_setting("real_conditions_since", v)
        return float(v)

    def real_delay(self):
        try:
            d = float(self.store.get_setting("real_delay") or 0)
        except (TypeError, ValueError):
            d = 0.0
        floor = max(self._race_arrive(), self.cfg.lab_fill_delay + self.REAL_STEP)
        # (one grown past what real orders take is brought back to it: 04.11.2026)
        return min(d, max(floor, self._race_arrive() + self.REAL_OVER)) if d else floor

    def _real_rates(self, since):
        # (only real money's refusals of the book itself: an error from Polymarket's side, a wallet not connected or an
        # order left resting aren't the delay, and counting them pushed the simulation's delay up; 04.11.2026)
        live = self.store._x("SELECT COUNT(*), COALESCE(SUM(status = 'filled'), 0) FROM bets WHERE mode = 'live'"
                             f" AND (status = 'filled' OR (status = 'rejected' AND {BOOK_REFUSED_SQL})) AND minutes > 0"
                             " AND ts >= ?", (since,))[0]
        # (the simulation's own orders, of the rules real money ran: like with like. A rule that rests its bids in the
        # book gets in every time and says nothing of the delay)
        rules = [r[0] for r in self.store._x(
            "SELECT DISTINCT variant FROM bets WHERE mode = 'live' AND status IN ('filled', 'rejected') AND minutes > 0"
            " AND ts >= ?", (since,)) if r[0]]
        same = f" AND variant IN ({','.join('?' * len(rules))})" if rules else ""
        sim = self.store._x("SELECT COUNT(*), COALESCE(SUM(status = 'filled'), 0) FROM bets WHERE mode = 'paper'"
                            " AND status IN ('filled', 'rejected') AND minutes > 0 AND ts >= ?" + same, (since, *rules))[0]
        if rules and sim[0] < self.REAL_NEED:  # (too few of them: all the simulation's, as before)
            sim = self.store._x("SELECT COUNT(*), COALESCE(SUM(status = 'filled'), 0) FROM bets WHERE mode = 'paper'"
                                " AND status IN ('filled', 'rejected') AND minutes > 0 AND ts >= ?", (since,))[0]
        return live, sim

    def _real_tick(self, now=None):
        now = now or time.time()
        d = self.real_delay()
        (ln, lf), (sn, sf) = self._real_rates(now - 86400)
        if ln >= self.REAL_NEED and sn >= self.REAL_NEED:
            live, shadow = lf / ln, sf / sn
            if shadow > live + 0.05:
                # (never more than REAL_OVER past the delay measured on real orders)
                d = min(self.REAL_MAX, max(self._race_arrive() + self.REAL_OVER, self.cfg.lab_fill_delay + self.REAL_STEP), d + self.REAL_STEP)
            elif shadow < live - 0.05:
                d = max(self.cfg.lab_fill_delay + self.REAL_STEP, d - self.REAL_STEP)
            self.store.set_setting("real_delay", f"{d:.2f}")
        for t in self.trackers:
            t.real_delay = d
        return d

    def real_view(self, db):
        """Each strategy's shadows: {"paper"|"lab": {key: {tried, filled, settled, wins, pnl, paid}}}, with the delay.
        Counted at most every half minute (the page asks every two seconds)."""
        hit = self.__dict__.get("_real_cache")
        if hit and time.time() - hit[0] < 30:
            return hit[1]
        out = self._real_view(db)
        self._real_cache = (time.time(), out)
        return out

    def _real_view(self, db):
        out = {}
        for mode in ():  # (the shadows of 1.242 are gone: the simulation and the lab themselves run on these conditions)
            out[mode] = {f"{a}|{m}|{v}": {"tried": n, "filled": f, "settled": st, "wins": w, "pnl": pnl, "paid": paid}
                         for a, m, v, n, f, st, w, pnl, paid in db.execute(
                             "SELECT asset, minutes, variant, COUNT(*), SUM(status = 'filled'), SUM(status = 'filled' AND pnl IS NOT NULL),"
                             " SUM(status = 'filled' AND pnl > 0), COALESCE(SUM(CASE WHEN status = 'filled' THEN pnl END), 0),"
                             " COALESCE(SUM(CASE WHEN status = 'filled' AND pnl IS NOT NULL THEN cost + fee END), 0)"
                             " FROM bets WHERE mode = ? AND status IN ('filled', 'rejected') GROUP BY asset, minutes, variant",
                             (mode + "_real",)).fetchall()}
        now = time.time()
        (ln, lf), (sn, sf) = self._real_rates(now - 86400)
        out["delay"] = self.real_delay()
        out["measured"] = self._race_arrive()
        out["live_rate"] = lf / ln if ln else None
        out["shadow_rate"] = sf / sn if sn else None
        return out

    def _race_arrive(self):
        """Our real delay from the signal to the order reaching the book (half the answer's way back), once real
        orders were timed; else the lab's."""
        Sp = (self.fills or {}).get("speed") or {}
        if (Sp.get("orders") or 0) >= self.FAST_ORDERS and Sp.get("decide") is not None and Sp.get("answer") is not None:
            return round(Sp["decide"] + Sp["answer"] / 2, 3)
        return self.cfg.lab_fill_delay

    def _race_tick(self, now=None, apart=True):
        now = now or time.time()
        if now - ((self.race or {}).get("ts") or 0) < self.RACE_EVERY or getattr(self, "_racing", False):
            return False
        self._racing = True
        try:
            args = (self.cfg.db_path, now, self._race_arrive(), self.cfg.fee_rate, self.cfg.fee_exponent)
            self.race = race.study_apart(*args) if apart else race.study(*args)
            self.store.set_setting("race_last", json.dumps(self.race))
            self.__dict__.pop("_hub_cache", None)
            self._bridge_tick(now)  # (a finding into the lab at once)
        except Exception as e:
            log.warning("Race study: %s", e)
            self.race = dict(self.race or {}, ts=now, error=f"{type(e).__name__}: {e}"[:200])
        finally:
            self._racing = False
        return True

    # The disk (30.10.2026: the server's filled up, and every write failed, the trading's too): checked every
    # minute. Under DISK_ROOM of it free (free space plus the room deleted rows left inside the database), the
    # write-ahead file is emptied, then the oldest recorded seconds go, a day at a time, down to DISK_DAYS.
    DISK_ROOM = 0.15
    DISK_DAYS = 3

    def tick_days(self):
        """The days of recorded seconds kept: the configured ones, or fewer while the disk is short."""
        try:
            return max(self.DISK_DAYS, min(self.cfg.keep_ticks_days, int(self.store.get_setting("keep_ticks_days") or 99)))
        except (TypeError, ValueError):
            return self.cfg.keep_ticks_days

    BALLAST = 64 * 1024 * 1024  # a file kept beside the database while there is room, deleted the moment there isn't:
    # deleting the old seconds needs room itself (each step goes through the write-ahead file first)

    def _ballast(self):
        return os.path.join(os.path.dirname(os.path.abspath(self.cfg.db_path)), "ballast.bin")

    def _disk_tick(self, now=None, quick=False):
        now = now or time.time()
        try:
            d = self.store.disk()
            room = lambda d: d["free"] + d["reusable"]
            ballast = self._ballast()
            if room(d) < d["total"] * self.DISK_ROOM:
                if os.path.exists(ballast):
                    os.remove(ballast)
                    log.warning("Disk short: the ballast file deleted (%d MB of room)", self.BALLAST // 2 ** 20)
                if quick:
                    self.disk = dict(d, days=self.tick_days(), ts=now, short=True)
                    return
                self.store.checkpoint()
                d = self.store.disk()
                days = self.tick_days()
                while room(d) < d["total"] * self.DISK_ROOM and days > self.DISK_DAYS:
                    days -= 1
                    n = self.store.prune_ticks(now - days * 86400)
                    try:
                        self.store.set_setting("keep_ticks_days", str(days))
                    except Exception:  # (the next minute writes it, with room made)
                        pass
                    d = self.store.disk()
                    log.warning("Disk short: recorded seconds kept %d days now (%d rows freed)", days, n)
            elif room(d) > d["total"] * 3 * self.DISK_ROOM and self.store.get_setting("keep_ticks_days"):
                self.store.set_setting("keep_ticks_days", None)  # (room again, a bigger disk: the configured days)
                log.warning("Disk: room again, recorded seconds kept %d days", self.tick_days())
            elif not os.path.exists(ballast) and d["free"] > d["total"] * 2 * self.DISK_ROOM and d["total"] > 20 * self.BALLAST:
                with open(ballast, "wb") as f:
                    f.truncate(0)
                    f.write(b"\0" * self.BALLAST)  # (written out, not sparse: it really holds the room)
            self.disk = dict(d, days=self.tick_days(), ts=now, short=room(d) < d["total"] * self.DISK_ROOM / 2)
        except Exception as e:  # (a full disk can fail even this: next minute again)
            log.warning("Disk check: %s", e)
            self.disk = dict(getattr(self, "disk", None) or {}, ts=now, error=f"{type(e).__name__}: {e}"[:200])

    # The final strategy (the owner, 30.10.2026: "even once it's ready, put it through one more, final, check: it has to
    # really be the final one"): the study's answer, ready (100 real orders), making money on the whole log and on its
    # later 30% alone (which chose nothing), is checked again: the same answer, still making money, a whole day and 50
    # new real orders later. Then it is "הסופית": its strategies cloned with its way in, named and starred, its mail
    # sent once; it trades real money only when the owner applies it (apply_final).
    FINAL_HOURS, FINAL_MORE = 24, 50

    def final_view(self):
        return dict(self._json_setting("final_state", {}), hours=self.FINAL_HOURS, more=self.FINAL_MORE,
                    candidate=self._json_setting("candidate_installed", None))

    # The owner, 31.10.2026: "one strategy that knows everything" (החכמה, smart.py). The final's study keeps telling its
    # stages, but it no longer puts strategies into the simulation or real money by itself (no candidate, no applying,
    # no challenger taking the place, no mail asking to open it): only החכמה trades by itself now.
    FINAL_AUTO = False

    def _final_tick(self, now=None):
        now = now or time.time()
        F = (self.livefit or {}).get("final") or {}
        st = self._json_setting("final_state", {})
        before = json.dumps(st, sort_keys=True)
        ok = bool(F.get("ready") and F.get("strategies") and (F.get("per_day") or 0) > 0 and (F.get("late_per_day") or 0) > 0)
        recipe = json.dumps([F.get(k) for k in ("strategies", "how_code", "together", "calm_only", "avoid", "room")], sort_keys=True)
        if st.get("confirmed"):
            st["latest"] = {"ok": ok, "per_day": F.get("per_day"), "same": recipe == st.get("recipe"), "ts": now}
            # The challenger (the owner, 31.10.2026: "one strategy, always being bettered on the side; a better formula
            # keeps being checked until it is pushed in and replaces the one before"): once the final trades real
            # money, a different recipe the study now finds best is followed the same way the final was (FINAL_HOURS
            # still the best, FINAL_MORE more real orders behind it, profitable on all and on the late part); then it
            # takes the final's place by itself, the one before kept as a version to go back to, and the owner mailed.
            if self.FINAL_AUTO and st.get("applied") and ok and recipe != st["recipe"]:
                ch = st.get("challenger") or {}
                if ch.get("recipe") != recipe:
                    ch = {"recipe": recipe, "since": now, "orders": F.get("orders") or 0}
                ch.update(final=F, checked=now)
                st["challenger"] = ch
                if now - ch["since"] >= self.FINAL_HOURS * 3600 and (F.get("orders") or 0) - ch["orders"] >= self.FINAL_MORE:
                    for a, m, v in st.get("keys") or []:
                        self.set_strategy_name(a, m, v, "הסופית הקודמת")
                        self.set_star(a, m, v, False)
                    previous = {k: st.get(k) for k in ("recipe", "final", "keys", "applied", "confirmed")}
                    st = {"recipe": recipe, "since": ch["since"], "orders": ch["orders"], "final": F, "confirmed": now,
                          "keys": self._final_clones(F), "previous": previous, "replaced": now,
                          "round": (st.get("round") or 1) + 1}
                    self.store.set_setting("final_state", json.dumps(st))
                    st = self.apply_final()
                    log.warning("A better final strategy replaced the one before: %s", st["keys"])
            elif st.get("challenger") and (not ok or recipe == st["recipe"]):
                st.pop("challenger")  # (it didn't stay the best: the final keeps its place)
        elif not ok:
            st = {}
        else:
            if st.get("recipe") != recipe:
                st = {"recipe": recipe, "since": now, "orders": F.get("orders") or 0}
            st.update(final=F, checked=now)
            if now - st["since"] >= self.FINAL_HOURS * 3600 and (F.get("orders") or 0) - st["orders"] >= self.FINAL_MORE:
                st["confirmed"] = now
                st["keys"] = self._final_clones(F)
                log.warning("The final strategy is confirmed: %s", st["keys"])
        if self.FINAL_AUTO and st.get("confirmed") and not st.get("mailed"):
            names = self.strategy_names()
            try:
                self.notifier.mail_final(st["final"], [names.get(f"{a}|{m}|{v}", v) for a, m, v in st["keys"]])
                st["mailed"] = now
            except Exception as e:
                st["mail_error"] = f"{type(e).__name__}: {e}"[:200]
        if self.FINAL_AUTO and F.get("strategies") and not self.store.get_setting("candidate_installed"):
            try:
                self.install_candidate()
            except Exception as e:
                log.warning("The final's candidate: %s", e)
        if self.FINAL_AUTO and st.get("confirmed") and not st.get("applied"):
            # (continuous improvement, the owner, 31.10.2026: through the four stages, it takes real money's place
            # by itself, mailed; each one before kept as a version in the settings to go back to)
            self.store.set_setting("final_state", json.dumps(st))
            st = self.apply_final()
        if json.dumps(st, sort_keys=True) != before:
            self.store.set_setting("final_state", json.dumps(st))
        return st

    def _final_clones(self, F):
        """The final strategy's strategies, each with its way in (after a refusal: rest in the book, or try again), named
        "הסופית" and starred: [[asset, minutes, key]]."""
        out, code = [], F.get("how_code") or ""
        for i, (a, m, v) in enumerate(F["strategies"]):
            V = lab.Variant.from_key(v)
            if code and V.resolution in lab.TAKERS and not V.entry:
                V = dataclasses.replace(V, entry=code)
            name = "הסופית" if len(F["strategies"]) == 1 else f"הסופית {i + 1}"
            self.set_strategy_name(a, m, V.key, name)
            self.set_star(a, m, V.key, True)
            out.append([a, int(m), V.key])
        return out

    TWO_SIDED = "ניצחון דו צדדי"

    def add_two_sided(self):
        """The owner (31.10.2026): the entry map's most profitable group made a strategy, into the simulation (a strategy
        like any other there: paused, pushed to real money, taken out by the owner). Its first leg: a side under 15c
        while our model sees an edge, in the middle of a 15-minute round; then it locks itself (the other side once the
        pair costs 98c at most). Once: taken out, it stays out."""
        if self.store.get_setting("two_sided_added"):
            return []
        v = lab.TWO_SIDED.key
        main = [dict(x) for x in self.main_strategies()]
        new = [a for a in self.cfg.assets if not any((x["asset"], x["minutes"], x["variant"]) == (a, 15, v) for x in main)]
        for a in new:
            self.set_strategy_name(a, 15, v, self.TWO_SIDED)
            main.append({"asset": a, "minutes": 15, "variant": v, "since": time.time()})
        if new:
            self._save_version(main, self.TWO_SIDED, "push", [], mode="sim")
            self._save_for("sim", main)
        self.store.set_setting("two_sided_added", "1")
        log.warning("%s in the simulation: %s", self.TWO_SIDED, new)
        return new

    CANDIDATE = "הסופית (מועמדת)"

    def install_candidate(self):
        """The owner (31.10.2026): the strategy the study now finds best, before it passes all four stages, into the
        simulation and real money alike, paused: the owner switches it on when they choose. Named "הסופית (מועמדת)"
        (the real "הסופית" only once it passes). Each install saved as a version, as any change of strategies."""
        F = (self.livefit or {}).get("final") or {}
        if not F.get("strategies"):
            raise ValueError("עוד אין מועמדת: המחקר עוד לא מצא נוסחה")
        code, keys = F.get("how_code") or "", []
        for i, (a, m, v) in enumerate(F["strategies"]):
            V = lab.Variant.from_key(v)
            if code and V.resolution in lab.TAKERS and not V.entry:
                V = dataclasses.replace(V, entry=code)
            self.set_strategy_name(a, m, V.key, self.CANDIDATE if len(F["strategies"]) == 1 else f"{self.CANDIDATE} {i + 1}")
            keys.append((a, int(m), V.key))
        now = time.time()
        for mode in ("sim", "live"):
            main = [dict(x) for x in self.strategies_for(mode)]
            new = [(a, m, k) for a, m, k in keys if not any((x["asset"], x["minutes"], x["variant"]) == (a, m, k) for x in main)]
            if not new:
                continue
            main += [{"asset": a, "minutes": m, "variant": k, "since": now, "paused": True} for a, m, k in new]
            self._save_version(main, "המועמדת (מושהית)", "push", [], mode=mode)
            self._save_for(mode, main)
        self.store.set_setting("candidate_installed", json.dumps({"ts": now, "keys": keys}))
        log.warning("The final's candidate, paused, in the simulation and real money: %s", keys)
        return keys

    def apply_final(self):
        """The owner's yes: the final strategy trades real money, in place of what traded there (kept as a version to go
        back to), with its ways (its room, one order a round and side, calm moments, the times it skips)."""
        st = self._json_setting("final_state", {})
        if not st.get("confirmed"):
            raise ValueError("הסופית עוד לא עברה את הבדיקה הסופית")
        F = st["final"]
        main = [{"asset": a, "minutes": m, "variant": v, "since": time.time()} for a, m, v in st["keys"]]
        self._save_version(main, f"הסופית {st.get('round') or 1}", "push", [], mode="live")
        self._save_for("live", main)
        if F.get("room") and int(F["room"]) in self.FILL_CAPS:
            self.set_fill_cap(int(F["room"]))
        st["applied"] = time.time()
        self.store.set_setting("final_state", json.dumps(st))
        self._apply_final()
        log.warning("The final strategy now trades real money: %s", st["keys"])
        return st

    def _apply_final(self):
        st = self._json_setting("final_state", {})
        F = st.get("final") or {}
        for t in getattr(self, "trackers", []):
            keys = {v for a, m, v in st.get("keys") or [] if (a, m) == (t.asset, t.minutes)}
            t.final_gates = ({"keys": keys, "calm": bool(F.get("calm_only")), "together": bool(F.get("together")),
                              "avoid": F.get("avoid") or []} if st.get("applied") and keys else None)

    LIVEFIT_EVERY = 1800  # the study built for real money (livefit.py): every half hour, in a process of its own

    def _livefit_tick(self, now=None, apart=True):
        now = now or time.time()
        if now - ((self.livefit or {}).get("ts") or 0) < self.LIVEFIT_EVERY or getattr(self, "_livefit_running", False):
            return False
        self._livefit_running = True
        try:
            args = (self.cfg.db_path, now, self.cfg.fee_rate, self.cfg.fee_exponent)
            with getattr(self, "_heavy", None) or threading.Lock():
                self.livefit = livefit.study_apart(*args) if apart else livefit.study_db(*args)
            self.store.set_setting("livefit_last", json.dumps(self.livefit))
            self._final_tick(now)
        except Exception as e:
            log.warning("Real-money study: %s", e)
            self.livefit = dict(self.livefit or {}, ts=now, error=f"{type(e).__name__}: {e}"[:200])
        finally:
            self._livefit_running = False
        return True

    BOTH_EVERY = 3 * 3600  # seconds between two replays of the lock rules (hedge.py, in a process of their own)

    def _both_tick(self, now=None, apart=True):
        now = now or time.time()
        err = (self.both_replay or {}).get("error") or ""
        # (after an error: again soon, but not after one that ran out of time: it would only run out of time again,
        # back to back, and starve every other study of the processor, 31.10.2026)
        every = self.BOTH_EVERY if "Timeout" in err else 600 if err else self.BOTH_EVERY
        if self.both_replay and "entry" not in self.both_replay and not err:
            every = 0  # (a replay from before the entry map, 30.10.2026: the next one at once)
        if now - ((self.both_replay or {}).get("ts") or 0) < every or getattr(self, "_both_running", False):
            return False
        self._both_running = True
        try:
            args = (self.cfg.db_path, now, self.cfg.fee_rate, self.cfg.fee_exponent)
            self.both_replay = hedge.study_apart(*args) if apart else hedge.study(*args)
            self.store.set_setting("both_last", json.dumps(self.both_replay))
            self.__dict__.pop("_hub_cache", None)
        except Exception as e:
            log.warning("Lock replay: %s", e)
            self.both_replay = dict(self.both_replay or {}, ts=now, error=f"{type(e).__name__}: {e}"[:200])
        finally:
            self._both_running = False
        return True

    def _wallets_tick(self, now=None, **kw):
        now = now or time.time()
        if now - ((self.wallets or {}).get("ts") or 0) < self.WALLETS_EVERY:
            return False
        cache = self._json_setting("wallet_conditions", {})
        db = connect(self.cfg.db_path)
        try:
            self.wallets = wallets.study(db, cache, **kw)
        except Exception as e:
            log.warning("Wallet study: %s", e)
            self.wallets = dict(self.wallets or {}, ts=now, errors=[f"{type(e).__name__}: {e}"[:200]])
        finally:
            db.close()
        self.store.set_setting("wallet_conditions", wallets.dumps_cache(cache))
        self.store.set_setting("wallets_last", json.dumps(self.wallets))
        self.__dict__.pop("_hub_cache", None)
        return True

    # The edge hub (the control center's top): the tests looking for an edge, each in plain words,
    # how far it is from an answer, and what it says now. Counted at most every MIX_GAP seconds.
    HUB_DAYS = 3  # the maker check's answer: this many days of rounds
    HUB_EVENTS = 50  # "who moves first": this many events in a group

    def hub_view(self):
        hit = self.__dict__.get("_hub_cache")
        if hit and time.time() - hit[0] < self.MIX_GAP:
            return hit[1]
        tracks = []
        # 1. Who moves first (read only, always running).
        W = self.lagwatch_view()
        G = W["groups"]
        found = [g for g in G if g["edge_found"]]
        most = max((g["events"] for g in G), default=0)
        best = max(G, key=lambda g: g["mark_mid_low"] if g["mark_mid_low"] is not None else -9, default=None)
        fast_found = [g for g in G if g.get("fast_edge")]
        fast_most = max((g.get("fast_n") or 0 for g in G), default=0)
        fast_best = max(G, key=lambda g: g["mark_fast_low"] if g.get("mark_fast_low") is not None else -9, default=None)
        tracks.append({"key": "speed", "running": True, "found": len(found), "progress": min(1.0, most / self.HUB_EVENTS),
                       "events": W["events"], "most": most, "need": self.HUB_EVENTS,
                       "fast_delay": W["settings"].get("fast_delay"), "fast_found": len(fast_found), "fast_most": fast_most,
                       "fast_best": fast_best and fast_best.get("fast_n") and {k: fast_best.get(k) for k in
                                                                              ("kind", "leader", "follower", "minutes", "fast_n", "mark_fast", "mark_fast_low")},
                       "best": best and {k: best[k] for k in ("kind", "leader", "follower", "minutes", "events", "mark_mid", "mark_mid_low")},
                       # (at our own speed, once measured, the question is open again until it has its events too)
                       "state": "found" if found or fast_found else "collecting" if most < self.HUB_EVENTS
                       or (W["settings"].get("fast_delay") is not None and fast_most < self.HUB_EVENTS) else "nothing"})
        # 2. The maker check (everyone's trades, as if we were the maker).
        K = (self.market_check or {}).get("maker") or {}
        kg = K.get("groups") or []
        kfound = [g for g in kg if g.get("edge_found")]
        days = K.get("days") or 0
        tracks.append({"key": "maker_check", "running": True, "found": len(kfound), "days": days, "need": self.HUB_DAYS,
                       "progress": min(1.0, days / self.HUB_DAYS), "rounds": K.get("rounds") or 0, "ts": (self.market_check or {}).get("ts"),
                       "best": kfound[0] if kfound else None,
                       "state": ("found" if kfound and days >= self.HUB_DAYS else "promising" if kfound else
                                 "collecting" if days < self.HUB_DAYS else "nothing")})
        # 3, 4. The lab's makers built on it: the resting order on the market's leader, and the one on
        # the model's price.
        board = (self.lab or {}).get("board") or []
        times = self.lab_times()
        order = {"proven": 0, "candidate": 1, "promising": 2, "collecting": 3, "failed": 4, "losing": 5}
        zones = [lab.Variant.from_key(k) for k in self._json_setting("lab_zones", [])]
        for key, test in (("zone_lab", lab.is_zone), ("fav_lab", lab.is_fav), ("twapm_lab", lambda v: v.resolution == "twapm")):
            grid = [v for m in (5, 15) for v in lab.variants_for(m) if test(v)] + [v for v in zones if test(v)]
            groups = sorted({lab.time_group(v.key) for v in grid})
            rows = []
            for b in board:
                try:
                    if test(lab.Variant.from_key(b["variant"])):
                        rows.append(b)
                except (ValueError, IndexError):
                    continue
            stages = {st: sum(1 for b in rows if b["status"] == st) for st in order}
            top = min(rows, key=lambda b: (order[b["status"]], -(b["roi_pessimistic"] if b["roi_pessimistic"] is not None else -9)), default=None)
            bets = sum(b["bets"] for b in rows)
            running = times is None or any(g in times for g in groups)
            progress, done = self._family_progress(rows)
            state = ("off" if not running else "found" if stages["proven"] else "promising" if stages["candidate"] else
                     "nothing" if rows and done == len(rows) else "collecting")
            tracks.append({"key": key, "running": running, "groups": groups, "rules": len(rows), "bets": bets, "stages": stages,
                           "progress": progress, "decided": done,
                           "best": top and {k: top[k] for k in ("asset", "minutes", "variant", "status", "bets", "roi", "roi_pessimistic", "oos_bets")},
                           "state": state})
        # 5. The owner's rule (26.10): the usual rule with its own filters (70-80c, 85% chance, the last 2 minutes).
        own = []
        for b in board:
            try:
                if lab.Variant.from_key(b["variant"]).min_chance:
                    own.append(b)
            except (ValueError, IndexError):
                continue
        ostages = {st: sum(1 for b in own if b["status"] == st) for st in order}
        obets = sum(b["bets"] for b in own)
        otop = min(own, key=lambda b: (order[b["status"]], -(b["roi_pessimistic"] if b["roi_pessimistic"] is not None else -9)), default=None)
        oprogress, odone = self._family_progress(own)
        tracks.append({"key": "owner_rule", "running": True, "rules": len(own), "bets": obets, "stages": ostages,
                       "progress": oprogress, "decided": odone,
                       "best": otop and {k: otop[k] for k in ("asset", "minutes", "variant", "status", "bets", "roi", "roi_pessimistic", "oos_bets")},
                       "state": ("found" if ostages["proven"] else "promising" if ostages["candidate"] else
                                 "nothing" if own and odone == len(own) else "collecting")})
        # 6. The end-of-round favourite (27.10): twelve rules, each over every coin together.
        E = (self.lab or {}).get("end_pooled") or []
        verdicts = {v: sum(1 for e in E if e["verdict"] == v) for v in ("proven", "stopped", "undecided", "collecting")}
        # (an answer for the family once every rule has its verdict: proven, or stopped under break-even)
        most = max((e["trades"] for e in E), default=0)
        etop = max(E, key=lambda e: ((e["lower"] or 0) - (e["break_even"] or 1)) if e["trades"] else -9, default=None)
        # (how far from an answer: a rule with a verdict counts whole, one still undecided by its share of
        # the way to its next checkpoint)
        eprog = sum(1.0 if e["verdict"] in ("proven", "stopped") else min(0.99, e["trades"] / (e.get("next") or lab.END_CHECKPOINTS[0]))
                    for e in E) / len(E) if E else 0.0
        tracks.append({"key": "end_fav", "running": True, "rules": len(E), "trades": sum(e["trades"] for e in E), "most": most,
                       "need": lab.END_CHECKPOINTS[0], "verdicts": verdicts, "progress": eprog,
                       "best": etop and {k: etop[k] for k in ("variant", "rule", "trades", "win_rate", "break_even", "lower", "verdict")},
                       "state": ("found" if verdicts["proven"] else "nothing" if E and verdicts["stopped"] == len(E)
                                 else "promising" if etop and etop["trades"] and (etop["win_rate"] or 0) > (etop["break_even"] or 1)
                                 and most >= lab.END_CHECKPOINTS[0] else "collecting")})
        # The chains and the floor (31.10.2026, chains.py)
        Ch = self.chains or {}
        Cc = Ch.get("chains") or {}
        tracks.append({"key": "chains", "running": True, "state": Cc.get("state") or "collecting", "data": Cc,
                       "progress": Cc.get("progress") or 0.0, "ts": Ch.get("ts"), "error": Ch.get("error")})
        Fl = Ch.get("floor") or {}
        tracks.append({"key": "floor", "running": True, "state": "found" if Fl.get("cents") else ("nothing" if Fl else "collecting"),
                       "data": dict(Fl, now=self.price_floor()), "progress": 1.0 if Fl else 0.0, "ts": Ch.get("ts")})
        # 7. Streaks (27.10): do every strategy's wins and losses come in runs? (streaks.py)
        S = self.streaks or {}
        row = next((r for r in S.get("rows") or [] if r["lookback"] == S.get("best")), None)
        tracks.append({"key": "streaks", "running": True, "state": S.get("state") or "collecting",
                       "progress": S.get("progress") or 0.0, "trades": S.get("trades") or 0,
                       "days": (S.get("span") or 0) / 86400, "need": self.STREAK_NEED / 86400, "best": row, "ts": S.get("ts")})
        # 8. Predicting the move (27.10): the coin's own move and who is buying, against the market's price.
        Pr = self.predict or {}
        tracks.append({"key": "predict", "running": True, "state": Pr.get("state") or "collecting",
                       "progress": Pr.get("progress") or 0.0, "rounds": Pr.get("rounds") or 0, "days": Pr.get("days") or 0.0,
                       "need": predict.NEED_DAYS, "ts": Pr.get("ts")})
        # 9, 10. Orders that don't go through (28.10): why, and whether 1-2 cents of room pays (fills.py).
        F = self.fills or {}
        W = F.get("why") or {}
        tracks.append({"key": "fill_why", "running": True, "state": W.get("state") or "collecting", "why": W,
                       "progress": F.get("why_progress") or 0.0})
        Sp = F.get("speed") or {}
        tracks.append({"key": "speed_tech", "running": True, "state": Sp.get("state") or "collecting", "speed": Sp,
                       "progress": Sp.get("progress") or 0.0, "gc": self.health.gc_view()})
        tracks.append({"key": "fill_room", "running": True, "state": F.get("room_state") or "collecting",
                       "room": F.get("room") or {}, "best": F.get("best"), "need": F.get("need") or fills.NEED,
                       "progress": F.get("room_progress") or 0.0,
                       "live_room": dict(self.room_status(), on=self.live.room, stop_n=self.ROOM_STOP_N),
                       "cheap": F.get("cheap") or {}, "cheap_below": self.live.CHEAP_BELOW,
                       "reach": F.get("reach") or {}, "fill_first": dict(self.fill_first_status(), max=self.fill_cap(),
                                                                         floor=self.FILL_FLOOR, stop_n=self.FILL_STOP_N),
                       "live_cheap": dict(self.cheap_room_status(), on=self.live.cheap_room, max=self.CHEAP_ROOM,
                                          stop_n=self.CHEAP_STOP_N)})
        # 11-16. The race for the shares (the panels of 29.10.2026): A-D (race.py), E (lead.py), F (wallets.py).
        Rc = self.race or {}
        for key in ("racing", "intent", "shading", "standing"):
            X = Rc.get(key) or {}
            tracks.append({"key": "race_" + key, "running": True, "state": X.get("state") or "collecting", "data": X,
                           "progress": X.get("progress") or 0.0, "ts": Rc.get("ts"), "error": X.get("error") or Rc.get("error"),
                           "need": race.NEED, "days": race.DAYS})
        Lv = self.leads.view()
        tracks.append({"key": "race_lead", "running": True, "state": Lv["state"], "data": Lv, "progress": Lv["progress"],
                       "connected": bool(getattr(getattr(self, "lead_stream", None), "connected", False))})
        Wl = self.wallets or {}
        tracks.append({"key": "race_wallets", "running": True, "state": Wl.get("state") or "collecting", "data": Wl,
                       "progress": Wl.get("progress") or 0.0})
        # 0. Both sides, locked (the owner and five panels, 30.10.2026): the replay at once, the lab on every round.
        Bt = self.both_replay or {}
        fam = ((getattr(self, "lab", None) or {}).get("families") or {}).get("pair") or {}
        tracks.append({"key": "both_lock", "running": True, "state": Bt.get("state") or "collecting", "data": Bt,
                       "progress": Bt.get("progress") or 0.0, "error": Bt.get("error"), "focus": self.lab_focus(),
                       "lab": {k: fam.get(k) for k in ("active", "settled_bets", "locked", "pnl", "paid", "per_round")}})
        Bd = self.lab_bridge()
        for t in tracks:  # (what each finding added to the lab, by itself)
            t["bridge"] = [{"code": e["code"], "n": len(e["keys"]), "since": e["since"]} for e in Bd.values() if e["track"] == t["key"]]
        out = {"tracks": tracks, "ts": time.time()}
        self._hub_cache = (time.time(), out)
        return out

    # A lab family's way to an answer: a rule is decided once proven or failed, or once it passed two
    # checkpoints (2 x FIRST_CHECKPOINT real fills) without becoming a candidate (it had its chances);
    # one still going counts by its share of that way. Returns (progress 0-1, rules decided).
    def _family_progress(self, rows):
        if not rows:
            return 0.0, 0
        enough = 2 * lab.FIRST_CHECKPOINT
        done = sum(1 for b in rows if b["status"] in ("proven", "failed") or
                   (b["status"] in ("losing", "promising", "collecting") and b["bets"] >= enough))
        part = sum(1.0 if b["status"] in ("proven", "failed") or (b["status"] in ("losing", "promising", "collecting") and b["bets"] >= enough)
                   else min(0.99, b["bets"] / enough) for b in rows)
        return part / len(rows), done

    MAX_ZONES = 16

    def _maker_zones(self):
        """Each group where the maker check found an edge becomes a maker of its own in the lab (a zone):
        takers selling a side at p lose to whoever buys it at p; takers buying a side at p lose to
        whoever sells it, the same as buying the other side at 1 - p. Kept once found (newest first, at
        most MAX_ZONES), so the lab goes on measuring them."""
        groups = ((self.market_check or {}).get("maker") or {}).get("groups") or []
        found = []
        for g in groups:
            if not g.get("edge_found"):
                continue
            lo, hi = g["price_lo"], g["price_hi"]
            if g["taker"] == "BUY":
                lo, hi = round(1 - hi, 2), round(1 - lo, 2)
            if hi <= 0.02 or lo >= 0.99:
                continue
            found.append(lab.zone_key(lo, hi, g["time_lo"], g["time_hi"]))
        have = self._json_setting("lab_zones", [])
        zones = list(dict.fromkeys(found + have))[:self.MAX_ZONES]
        if zones != have:
            self.store.set_setting("lab_zones", json.dumps(zones))
            log.warning("Maker zones from the maker check: %s", ", ".join(zones))
            if getattr(self, "current_variants", None) is not None:
                self._refresh_lab_variants()

    def lagwatch_view(self):
        hit = self.__dict__.get("_lag_cache")
        if hit and time.time() - hit[0] < self.MIX_GAP:
            return hit[1]
        out = self.lagwatch.summary()
        self._lag_cache = (time.time(), out)
        return out

    def _market_check_tick(self):
        """Every quarter of an hour (the first a minute after a start, when the streams are up)."""
        if not getattr(self, "_market_check_ran", False):
            self._market_check_ran = True
            if self._stop.wait(60):  # (the first a minute after a start, when the streams are up)
                return
        self.refresh_market_check()

    def refresh_market_check(self):
        db = connect(self.cfg.db_path)
        try:
            started = time.time()
            out = dict(marketcheck.study(db, self.cfg), maker=marketcheck.maker_study(db, self.cfg))
            self.market_check = dict(out, ts=time.time(), took=time.time() - started)
            self._maker_zones()
        finally:
            db.close()
        self.store.set_setting("market_check_last", json.dumps(self.market_check))

    # The streak study: every lab trade of the last STREAK_DAYS days, every family together. The signal is
    # what the trades that had already ended said in the last half hour to four hours (set before any
    # data); a week of trades before a verdict.
    STREAK_DAYS = 30
    STREAK_LOOKBACKS = (1800, 3600, 7200, 14400)
    STREAK_NEED = 7 * 86400

    def _streaks_tick(self):
        if not getattr(self, "_streaks_ran", False):
            self._streaks_ran = True
            if self._stop.wait(120):  # (not on top of a start's other work)
                return
        self.refresh_streaks()

    def refresh_streaks(self, now=None):
        now = now or time.time()
        db = connect(self.cfg.db_path)
        try:
            since = (now - self.STREAK_DAYS * 86400,)
            lab_ = " FROM bets WHERE mode = 'lab' AND pnl IS NOT NULL AND cost + fee > 0 AND shares > 0 AND ts >= ?"
            # (summed in the database: the lab makes tens of thousands of trades a day; a minute's bucket
            # is finer than the study's, and a round's trades end with it: its last second, plus the few
            # the result takes to arrive)
            started = db.execute("SELECT CAST(ts / 60 AS INTEGER) * 60, SUM(pnl), SUM(cost + fee), COUNT(*)" + lab_
                                 + " GROUP BY 1", since).fetchall()
            ended = db.execute("SELECT window_start + minutes * 60 + 5, SUM(pnl), SUM(cost + fee), COUNT(*)" + lab_
                               + " GROUP BY 1", since).fetchall()
        finally:
            db.close()
        out = streaks.study([tuple(r) for r in started], [tuple(r) for r in ended], self.STREAK_LOOKBACKS, 600,
                            self.STREAK_NEED, min_recent=20)
        self.streaks = dict(out, ts=now, unit="seconds")
        self.store.set_setting("streaks_last", json.dumps(self.streaks))
        self.__dict__.pop("_hub_cache", None)

    FAST_ORDERS = 20  # real orders timed before "who moves first" is priced at our speed too
    PREDICT_GAP = 900  # seconds between two studies (the readings are taken every two minutes)
    PREDICT_GAP_CLOSED = 3600  # ... of the fill study alone, while the lab is closed

    def _predict_tick(self, now=None):
        now = now or time.time()
        # (the lab closed: the prediction study, research and nothing else, rests (its readings are taken up again from
        # where they stopped when the lab opens); the fill study, which real money's room stands on, an hour apart.
        # 19.11.2026: the two took 12% of the one processor)
        closed = self.lab_closed()
        gap = self.PREDICT_GAP_CLOSED if closed else self.PREDICT_GAP
        last = (self.fills or {}).get("ts") if closed else (self.predict or {}).get("ts")
        if closed and last and now - last < gap:
            return
        db = connect(self.cfg.db_path)
        try:
            if not closed:
                predict.record(db)
            if not last or now - last >= gap:
                if not closed:
                    with getattr(self, "_heavy", None) or threading.Lock():
                        self.predict = dict(predict.study(db, self.cfg.fee_rate, self.cfg.fee_exponent, since=now - 90 * 86400), ts=now)
                    self.store.set_setting("predict_last", json.dumps(self.predict))
                self.fills = dict(fills.study(db, since=now - 30 * 86400), ts=now,
                                  speed=fills.speed(db, since=now - 14 * 86400, our_delay=self.cfg.lab_fill_delay),
                                  reach={m: fills.reach(db, now - 14 * 86400, m, self.cfg.fee_rate, self.cfg.fee_exponent)
                                         for m in ("paper", "live")})
                Sp = self.fills["speed"]
                # (who moves first, priced also at our own speed once real orders were timed: the signal to
                # the order reaching the book, about half its way there and back)
                if Sp["orders"] >= self.FAST_ORDERS and Sp["decide"] is not None and Sp["answer"] is not None:
                    self.lagwatch.fast_delay = round(Sp["decide"] + Sp["answer"] / 2, 2)
                self.store.set_setting("fills_last", json.dumps(self.fills))
                self._room_tick(now)
                self.__dict__.pop("_hub_cache", None)
        finally:
            db.close()

    # The room (the owner's decision of 28.10.2026): real money's strategies may pay 1-2 cents over the price
    # their strategy saw (live.py: never past the rule's edge or the risk/reward filter), only once the room
    # study (fills.py) found it pays on the simulation's own refused orders. 1 cent first; 2 once real
    # money's own trades that paid more made money and the study finds 2 cents pays too. If real money's
    # trades that paid more lose, the room stops for good (until the owner starts it again).
    ROOM_STOP_N = 20  # real trades that paid over the price seen, settled, before they can stop the room
    ROOM_UP_N = 30  # ... before 2 cents

    def room_status(self):
        return self._json_setting("live_room", {})

    def _room_live(self, since, cheap=None):
        """Real money's trades that paid over the price their strategy saw, settled: (how many, profit).
        cheap: True, only the cheap sides' (the cheap room's); False, all but them (while the cheap room is on,
        they are its to judge)."""
        part = {True: " AND seen < ?", False: " AND seen >= ?"}.get(cheap, "")
        n, pnl = self.store._x("SELECT COUNT(*), COALESCE(SUM(pnl), 0) FROM bets WHERE mode = 'live' AND status = 'filled'"
                               " AND pnl IS NOT NULL AND seen IS NOT NULL AND avg_price > seen + 1e-9 AND ts >= ?" + part,
                               (since,) + ((self.live.CHEAP_BELOW,) if part else ()))[0]
        return int(n), float(pnl)

    def _room_tick(self, now=None):
        now = now or time.time()
        R, F = self.room_status(), self.fills or {}
        before = dict(R)
        cents = 0
        if not R.get("stopped") and F.get("room_state") == "found":
            since = R.setdefault("since", now)
            n, pnl = self._room_live(since, False if self.live.cheap_room else None)
            R.update(n=n, pnl=pnl)
            if n >= self.ROOM_STOP_N and pnl < 0:
                R["stopped"] = {"ts": now, "n": n, "pnl": pnl}
                log.warning("Room stopped: %d real trades that paid more lost $%.2f", n, -pnl)
            else:
                two = (F.get("room") or {}).get("paper2") or {}
                up = n >= self.ROOM_UP_N and pnl > 0 and (two.get("z") or 0) >= fills.Z and (two.get("roi") or 0) > 0
                cents = 2 if R.get("cents") == 2 or up else 1
        R["cents"] = cents
        if R != before:
            self.store.set_setting("live_room", json.dumps(R))
        self.live.room = cents
        self._cheap_room_tick(now)
        return R

    # The cheap room (the owner's decision of 29.10.2026: "it may make less, as long as it makes money"): on a
    # side under 20 cents, whose win pays 4x and more, real money may pay up to 5 cents over the price seen,
    # with the same bounds as the room (live.py: never past the rule's edge or the risk/reward filter), on
    # from the start. It stops by itself when real money's own trades that paid more there lose after
    # CHEAP_STOP_N of them (a cheap side wins one time in four or five: fewer would be noise), or when the
    # study (fills.py) has enough of the simulation's refused cheap orders and 5 cents more lost on them.
    CHEAP_ROOM = 5
    CHEAP_STOP_N = 40

    def cheap_room_status(self):
        return self._json_setting("live_cheap_room", {})

    def _cheap_room_tick(self, now=None):
        now = now or time.time()
        C = self.cheap_room_status()
        before = dict(C)
        cents = 0
        if not C.get("off") and not C.get("stopped"):
            since = C.setdefault("since", now)
            n, pnl = self._room_live(since, True)
            C.update(n=n, pnl=pnl)
            S = (((self.fills or {}).get("cheap") or {}).get("rooms") or {}).get(str(self.CHEAP_ROOM)) or {}
            if n >= self.CHEAP_STOP_N and pnl < 0:
                C["stopped"] = {"ts": now, "why": "live", "n": n, "pnl": pnl}
            elif S.get("settled", 0) >= fills.NEED and (S.get("roi") or 0) <= 0:
                C["stopped"] = {"ts": now, "why": "study", "n": S["settled"], "pnl": S.get("pnl") or 0.0}
            else:
                cents = self.CHEAP_ROOM
            if C.get("stopped"):
                log.warning("Cheap room stopped: %s", C["stopped"])
        C["cents"] = cents
        if C != before:
            self.store.set_setting("live_cheap_room", json.dumps(C))
        self.live.cheap_room = cents
        self._fill_first_tick(now)
        return C

    # Getting into the very same trades, most of them (the owner, 30.10.2026: "85% and more"): real money's
    # strategies may pay what it takes, by the study of what the refused orders needed (fills.reach): the least
    # cents reaching 85% by the price the order wants, at most FILL_MAX over the price seen, and never past a
    # FILL_FLOOR edge after the fee (our model still sees the share worth more than it costs). On from the
    # start (the owner's request); with no study yet, FILL_MAX; it stops by itself when real money's trades that
    # paid more than the regular room lose after FILL_STOP_N of them, and the owner's switch is on the live tab.
    FILL_MAX = 15
    FILL_FLOOR = 0.03
    FILL_STOP_N = 40

    # The most it may pay over the price seen: the owner's (30.10.2026: 15c paid more on the big jumps and still
    # didn't get in; 5c catches the small moves and lets the big jumps go). FILL_MAX: the most there is.
    FILL_CAPS = (3, 5, 10, 15)
    FILL_CAP = 5

    def fill_cap(self):
        try:
            c = int(self.store.get_setting("fill_first_max") or self.FILL_CAP)
        except (TypeError, ValueError):
            c = self.FILL_CAP
        return max(1, min(c, self.FILL_MAX))

    def set_fill_cap(self, cents):
        cents = int(cents)
        if cents not in self.FILL_CAPS:
            raise ValueError("סכום לא מוכר")
        self.store.set_setting("fill_first_max", str(cents))
        log.warning("Fill-first: at most %d cents over the price seen", cents)
        self.__dict__.pop("_hub_cache", None)
        return self._fill_first_tick()

    def fill_first_status(self):
        return self._json_setting("live_fill_first", {})

    def _fill_first_live(self, since):
        n, pnl = self.store._x("SELECT COUNT(*), COALESCE(SUM(pnl), 0) FROM bets WHERE mode = 'live' AND status = 'filled'"
                               " AND pnl IS NOT NULL AND seen IS NOT NULL AND avg_price > seen + 0.025 AND ts >= ?", (since,))[0]
        return int(n), float(pnl)

    def _fill_first_tick(self, now=None):
        now = now or time.time()
        C = self.fill_first_status()
        before = dict(C)
        on = False
        if not C.get("off") and not C.get("stopped"):
            since = C.setdefault("since", now)
            n, pnl = self._fill_first_live(since)
            C.update(n=n, pnl=pnl)
            if n >= self.FILL_STOP_N and pnl < 0:
                C["stopped"] = {"ts": now, "n": n, "pnl": pnl}
                log.warning("Fill-first stopped: %d real trades that paid more lost $%.2f", n, -pnl)
            else:
                on = True
                R = (self.fills or {}).get("reach") or {}
                src = R.get("live") if (R.get("live") or {}).get("refused", 0) >= 30 else R.get("paper") or {}
                cap = self.fill_cap()
                C["bands"] = {str(b["lo"]): min(b["r85"], cap) for b in src.get("bands") or [] if b.get("r85")}
                C["default"] = min(src.get("r85") or cap, cap)
                C["from"] = src.get("mode")
        C["on"] = on
        if C != before:
            self.store.set_setting("live_fill_first", json.dumps(C))
        self.live.fill_room = (C.get("bands") or {}, C.get("default") or 0) if on else None
        self.live.fill_floor = self.FILL_FLOOR
        return C

    def set_fill_first(self, on):
        """The owner's switch: on (again: its count starts over) or off."""
        self.store.set_setting("live_fill_first", json.dumps({} if on else {"off": True}))
        self.__dict__.pop("_hub_cache", None)
        return self._fill_first_tick()

    def set_cheap_room(self, on):
        """The owner turns the cheap room on (again: its count starts over) or off."""
        self.store.set_setting("live_cheap_room", json.dumps({} if on else {"off": True}))
        self.__dict__.pop("_hub_cache", None)
        return self._cheap_room_tick()

    def restart_room(self):
        """The owner starts a stopped room again: its count starts over."""
        self.store.set_setting("live_room", json.dumps({}))
        self.__dict__.pop("_hub_cache", None)
        return self._room_tick()

    PING_HOST = "clob.polymarket.com"  # Polymarket's order book: where a real order goes

    def _ping(self):
        """The network's round trip to Polymarket's order book: a connection's opening (one trip there and
        back), the best of three, every few minutes (fills.speed)."""
        import socket
        best = None
        for _ in range(3):
            t0 = time.perf_counter()
            try:
                socket.create_connection((self.PING_HOST, 443), timeout=5).close()
            except OSError:
                continue
            ms = (time.perf_counter() - t0) * 1000
            best = ms if best is None else min(best, ms)
        if best is not None:
            self.store.add_ping(time.time(), self.PING_HOST, round(best, 1))

    # ---------- consensus (lab.CONS_RULES, the owner 29.10.2026): many of the lab's rules agreeing ----------
    GOOD = ("promising", "candidate", "proven")

    def _set_good(self, board):
        good = {}
        for b in board:
            if b["status"] in self.GOOD and not b["variant"].startswith("cons"):
                good.setdefault((b["asset"], b["minutes"]), set()).add(b["variant"])
        for t in self.trackers:
            t.good = good.get((t.asset, t.minutes), set())

    def consensus_view(self):
        """The consensus rules on the lab's board, beside the good rules' own pooled result (the bar to beat)."""
        board = (self.lab or {}).get("board") or []
        rows = [{k: b.get(k) for k in ("asset", "minutes", "variant", "rule", "bets", "wins", "pnl", "paid", "roi", "roi_pessimistic", "status", "next")}
                for b in board if b["variant"].startswith("cons")]
        good = [b for b in board if b["status"] in self.GOOD and not b["variant"].startswith("cons")]
        paid = sum(b.get("paid") or 0 for b in good)
        cons_paid = sum(r.get("paid") or 0 for r in rows)
        return {"rows": rows, "good_n": len(good), "good_bets": sum(b["bets"] for b in good),
                "good_roi": sum(b.get("pnl") or 0 for b in good) / paid if paid else None,
                "cons_roi": sum(r.get("pnl") or 0 for r in rows) / cons_paid if cons_paid else None,
                "cons_bets": sum(r.get("bets") or 0 for r in rows)}

    # ---------- the workshop (refine.py, the owner 29.10.2026): a winning strategy cloned into the lab ----------
    REFINE_STUDY_EVERY = 6 * 3600  # the replay again (new rounds recorded since)

    def refine_list(self):
        """The workshops, each with its versions; a kind of version added to the workshop since one began (refine.candidates)
        joins it, so a strategy already in the workshop is tried on it too."""
        ws = self._json_setting("lab_refine", [])
        for w in ws:
            try:
                have = {c["key"] for c in w["variants"]}
                w["variants"] = w["variants"] + [c for c in refine.candidates(w["base"], w["minutes"]) if c["key"] not in have]
            except (ValueError, KeyError):
                pass
        return ws

    def refine_start(self, asset, minutes, key):
        """The strategy `key` on (asset, minutes), cloned into the lab with its versions (refine.candidates),
        and the replay study started. Where it runs (the simulation, real money) nothing changes."""
        minutes = int(minutes)
        lab.Variant.from_key(key)  # (a key the lab can read, or ValueError)
        if not any(t.asset == asset and t.minutes == minutes for t in self.trackers):
            raise ValueError("אין שוק כזה")
        wid = _key(asset, minutes, key)
        ws = [w for w in self.refine_list() if w["id"] != wid]
        ws.append({"id": wid, "asset": asset, "minutes": minutes, "base": key, "started": time.time(),
                   "variants": refine.candidates(key, minutes)})
        self.store.set_setting("lab_refine", json.dumps(ws))
        log.warning("Workshop: %s cloned into the lab with %d versions", wid, len(ws[-1]["variants"]))
        if getattr(self, "current_variants", None) is not None:
            self._refresh_lab_variants()
        threading.Thread(target=self.refine_study, args=(wid,), daemon=True, name="refine").start()
        return ws[-1]

    def refine_stop(self, wid):
        ws = [w for w in self.refine_list() if w["id"] != wid]
        self.store.set_setting("lab_refine", json.dumps(ws))
        self.store.set_setting(f"refine_study:{wid}", None)
        if getattr(self, "current_variants", None) is not None:
            self._refresh_lab_variants()
        return {"ok": True}

    def refine_study(self, wid):
        """The replay of the clone and its versions on the recorded seconds, and where real money missed."""
        w = next((x for x in self.refine_list() if x["id"] == wid), None)
        if w is None:
            return None
        args = (self.cfg.db_path, w["asset"], w["minutes"], w["base"], [c["key"] for c in w["variants"]],
                self.cfg.fee_rate, self.cfg.fee_exponent, time.time())
        out = None
        if self.streaming:  # (on the server: a process of its own, behind the trading: it reads two weeks of seconds)
            try:
                import concurrent.futures
                import multiprocessing
                with concurrent.futures.ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"),
                                                            initializer=os.nice, initargs=(15,)) as proc:
                    out = proc.submit(refine.study, *args).result(timeout=1800)
            except Exception as e:
                log.warning("Workshop study in its own process: %s", e)
                return None
        if out is None:
            out = refine.study(*args)
        self.store.set_setting(f"refine_study:{wid}", json.dumps(out))
        log.warning("Workshop: %s replayed on %d rounds", wid, out["rounds"])
        return out

    # ---------- what the research learns, into the lab by itself (the owner, 29.10.2026) ----------
    # "Whatever the research finds that helps or improves goes at once into a new, cloned, better strategy."
    # A finding of the research center that changes how a strategy enters becomes a clone of every taker rule
    # running in the simulation or with real money, with that entry (lab.Variant.entry), in the lab: from
    # there the same stages as every strategy, and to real money only on the owner's word. The findings that
    # don't change a strategy (a score, a measurement, the wallets) say so on their card.
    BRIDGE_EVERY = 600

    def bridge_findings(self):
        """The research's findings that change how a strategy enters: [(the card, the entry)]."""
        out = []
        R = self.race or {}
        I = R.get("intent") or {}
        if I.get("state") == "found" and I.get("best"):
            out.append(("race_intent", f"i{int(I['best'])}"))
        for b in (R.get("shading") or {}).get("bands") or []:
            if b.get("state") == "found" and b.get("best") and ("race_shading", f"m{int(b['best'])}") not in out:
                out.append(("race_shading", f"m{int(b['best'])}"))
        D = R.get("standing") or {}
        if D.get("state") == "found" and D.get("best") is not None:
            out.append(("race_standing", f"s{round(float(D['best']) * 100)}"))
        F = self.fills or {}
        if F.get("room_state") == "found" and F.get("best"):
            out.append(("fill_room", f"m{int(F['best'])}"))
        # The gates (lab.Variant.gate, "g..."): our model fed by the futures, the streaks, the prediction's signal.
        if self.leads.view().get("state") == "found":
            out.append(("race_lead", "gf"))
        if (self.streaks or {}).get("state") == "found":
            out.append(("streaks", "gk"))
        P = self.predict or {}
        if P.get("state") == "found" and (P.get("best") or {}).get("feature"):
            out.append(("predict", "gp" + P["best"]["feature"]))
        return out

    def _bridge_bases(self):
        """The strategies a finding is cloned from: every taker rule running in the simulation or with real money."""
        out = {}
        for mode in ("sim", "live"):
            for m in self.strategies_for(mode):
                v = _rule(m["variant"])
                if v and v.resolution in lab.TAKERS and not v.entry and not v.gate:
                    out[(m["asset"], int(m["minutes"]), m["variant"])] = v
        return out

    def lab_bridge(self):
        return self._json_setting("lab_bridge", {})

    # ---------- the deep review (the owner, 15.11.2026: "the most advanced model, over all the strategies, once") ----------
    def deep_review_start(self, asker=None):
        """Claude's most capable model over the lab's board and the strategies in the simulation and real money, in a
        thread; its new rules go into the lab (measured there like every other; nothing trades by it). The owner's click."""
        from . import deepreview
        if not research.configured() and asker is None:
            raise ValueError("חסר ANTHROPIC_API_KEY בשרת")
        if self.__dict__.get("_deep_running"):
            return {"status": "running"}
        self._deep_running = True
        stage = lambda text, ts=time.time(): self.store.set_setting("deep_review", json.dumps({"status": "running", "ts": ts, "stage": text}))
        stage("אוסף את הנתונים")

        def go():
            started = time.time()
            used, out = None, None
            try:
                # (right after an update the lab's table isn't counted yet: counted here first, never "try later";
                # the owner, 15.11.2026: "it tells me the lab is still loading")
                if not (self.lab or {}).get("board"):
                    stage("סופר את המעבדה אחרי העדכון (כמה דקות)")
                    with self._learn_lock:
                        if not (self.lab or {}).get("board"):
                            self.refresh_lab()
                if not (self.lab or {}).get("board"):
                    raise ValueError("אין עדיין כללים עם תוצאות במעבדה")
                stage("המודל קורא וחושב (כמה דקות)")
                data = deepreview.poly_data(self)
                text, used = (asker or deepreview.ask)(deepreview.POLY_PROMPT.format(data=json.dumps(data, ensure_ascii=False, default=str)))
                raw = deepreview.parse(text)
                items = deepreview.poly_clean(self, raw)
                deepreview.poly_add(self, items, started)
                out = {"status": "done", "ts": time.time(), "report": str(raw.get("report") or "")[:3000],
                       "strategies": [{k: str(x.get(k) or "")[:300] for k in ("key", "verdict", "weak", "why")}
                                      for x in (raw.get("strategies") or []) if isinstance(x, dict)][:20],
                       "items": items, "cost": round((used or {}).get("cost") or 0.0, 2)}
            except Exception as e:
                out = {"status": "error", "ts": time.time(), "error": f"{type(e).__name__}: {e}"[:300],
                       "cost": round((used or {}).get("cost") or 0.0, 2)}
                log.warning("Polybot deep review: %s", e)
            try:
                if used and used.get("cost"):
                    self.store.add_research(started, deepreview.MODEL, error="deep review", cost=used["cost"])  # (its cost, counted)
            finally:
                self.store.set_setting("deep_review", json.dumps(out))
                self._deep_running = False
        threading.Thread(target=go, daemon=True, name="poly-deep").start()
        return {"status": "running"}

    def deep_review_view(self):
        R = self._json_setting("deep_review", {"status": "none"})
        if R.get("status") == "running" and not self.__dict__.get("_deep_running"):  # (the server was updated under it)
            R = {"status": "error", "ts": R.get("ts"), "error": "הבדיקה נקטעה כי השרת התעדכן באמצע. אפשר להתחיל שוב."}
        if R.get("items"):  # (each new rule's record in the lab so far)
            board = {(b["asset"], b["minutes"], b["variant"]): b for b in (getattr(self, "lab", None) or {}).get("board") or []}
            for it in R["items"]:
                b = board.get((it["asset"], it["minutes"], it["key"])) or {}
                it["lab"] = {k: b.get(k) for k in ("bets", "roi", "roi_pessimistic", "status")}
        return R

    def _bridge_keys(self, asset, minutes):
        return [k for e in self.lab_bridge().values() for a, m, k in e["keys"] if (a, int(m)) == (asset, minutes)]

    def _bridge_tick(self, now=None):
        now = now or time.time()
        B = self.lab_bridge()
        before = json.dumps(B, sort_keys=True)
        bases = self._bridge_bases()
        for track, code in self.bridge_findings():
            e = B.setdefault(f"{track}|{code}", {"track": track, "code": code, "since": now, "keys": []})
            have = {tuple(k) for k in e["keys"]}
            for (a, m, _), v in bases.items():
                change = {"gate": code[1:]} if code.startswith("g") else {"entry": code}
                clone = dataclasses.replace(v, filter_ratio=0.0, stake=0.0, **change).key
                if (a, m, clone) not in have:
                    e["keys"].append([a, m, clone])
                    have.add((a, m, clone))
        if json.dumps(B, sort_keys=True) != before:
            self.store.set_setting("lab_bridge", json.dumps(B))
            log.warning("Research -> lab: %s", {k: len(e["keys"]) for k, e in B.items()})
            self.__dict__.pop("_hub_cache", None)
            if getattr(self, "current_variants", None) is not None:
                self._refresh_lab_variants()
        return B

    def _refine_keys(self, asset, minutes):
        return [k for w in self.refine_list() if (w["asset"], w["minutes"]) == (asset, minutes)
                for k in [w["base"]] + [c["key"] for c in w["variants"]]]

    def _refine_seed(self):
        """Once (the owner, 29.10.2026): Bitcoin's 5-minute strategy with the 12-point edge that runs with real
        money, cloned into the workshop."""
        if self.store.get_setting("refine_seeded"):
            return
        for m in self.live_main():
            if m["asset"] == "btc" and int(m["minutes"]) == 5 and m["variant"].startswith("twap|0.12|"):
                self.refine_start("btc", 5, m["variant"])
                self.store.set_setting("refine_seeded", "1")
                break

    def _refine_tick(self, now=None):
        now = now or time.time()
        try:
            self._refine_seed()
        except Exception as e:
            log.warning("Workshop seed: %s", e)
        for w in self.refine_list():
            st = self._json_setting(f"refine_study:{w['id']}", None) or {}
            if now - (st.get("ts") or 0) >= self.REFINE_STUDY_EVERY and not getattr(self, "_refining", False):
                self._refining = True
                try:
                    self.refine_study(w["id"])
                except Exception as e:
                    log.warning("Workshop study %s: %s", w["id"], e)
                finally:
                    self._refining = False

    def refine_view(self):
        board = {(b["asset"], b["minutes"], b["variant"]): b for b in ((self.lab or {}).get("board") or [])}
        out = []
        for w in self.refine_list():
            st = self._json_setting(f"refine_study:{w['id']}", None) or {}
            J = st.get("judge") or {}
            rows = []
            for c in [{"key": w["base"], "goal": "base", "what": "השכפול: אותה אסטרטגיה בדיוק"}] + w["variants"]:
                b = board.get((w["asset"], w["minutes"], c["key"])) or {}
                rows.append({**c, "rule": lab.describe(c["key"]),
                             "lab": {k: b.get(k) for k in ("bets", "wins", "pnl", "roi", "roi_pessimistic", "status", "next")} if b else None,
                             "replay": J.get(c["key"])})
            out.append({"id": w["id"], "asset": w["asset"], "minutes": w["minutes"], "base": w["base"], "started": w["started"],
                        "rule": lab.describe(w["base"]), "rows": rows,
                        "study": {k: st.get(k) for k in ("ts", "rounds", "first", "last", "fidelity", "misses", "since")}})
        return out

    # The research center's finished cards the owner put away (an X): only hidden, their studies go on.
    def research_hidden(self):
        return self._json_setting("research_hidden", [])

    def hide_research(self, key, hidden=True):
        if not isinstance(key, str) or not 0 < len(key) <= 80:
            raise ValueError("bad request")
        keys = [k for k in self.research_hidden() if k != key] + ([key] if hidden else [])
        self.store.set_setting("research_hidden", json.dumps(keys))
        return keys

    def _analysis_tick(self):
        with self._learn_lock:
            self.refresh_analysis()

    def _lab_tick(self):
        with self._learn_lock:
            if time.time() - getattr(self, "_lab_at", 0.0) >= self.LAB_GAP:
                self.refresh_lab()

    def _guard(self, key, fn, *args):
        try:
            fn(*args)
            self.errors.pop(key, None)
        except Exception as e:
            self.errors[key] = f"{type(e).__name__}: {e}"
            # Network hiccups are normal; log each market's error at most once a minute.
            if time.time() - self._last_logged.get(key, 0) > 60:
                log.warning("%s: %s", key.upper(), e)
                self._last_logged[key] = time.time()

    EXCHANGE_GAP = 0.02  # seconds: the fastest an exchange's price is passed on for one coin

    def _dispatch(self, fn, *args):
        pool = self.taker_pool if getattr(fn, "__name__", "") == "_live_orders" else self.live_pool
        pool.submit(self._guard, "live", fn, *args)

    def _warm_live(self):
        """Every few seconds: the markets real money may order on (its strategies', and the simulation's,
        which the owner can copy), their details loaded ahead (LiveTrader.warm)."""
        if not self.live.armed():
            return
        keys = {(m["asset"], m["minutes"]) for m in self.live_main() + self.main_strategies()}
        tokens = [tok for t in self.trackers if (t.asset, t.minutes) in keys for m in (t.market, t.next_market) if m
                  for tok in (m.get("up_token"), m.get("down_token")) if tok]
        self.live.warm(tokens)

    def _lookup_async(self, tracker, start):
        tracker.last_lookup = time.time()
        self.pool.submit(self._guard, tracker.key, tracker._lookup, start)

    # REST mode
    def _rest_loop(self):
        with ThreadPoolExecutor(len(self.trackers)) as pool:
            while not self._stop.is_set():
                now = time.time()
                futures = [pool.submit(self._guard, t.key, t.step, now) for t in self.trackers]
                for f in futures:
                    f.result()
                self._stop.wait(max(0.0, self.cfg.poll_seconds - (time.time() - now)))

    # Streaming mode
    def _stream_thread(self):
        # (uvloop, the same loop written in C, was measured on 21.11.2026: 75 millionths of a second of the loop's
        # processor a message came down to 61. Not taken: side by side for ten minutes the order books were late by
        # half a second and more in 37% of the looks with it and 22% without, and that test couldn't say why.)
        asyncio.run(self._stream_main())

    def _lead_thread(self):
        """Experiment E's feed (Binance's futures, hundreds of messages a second, measured only): on a loop of its
        own, so reading it never puts a message in front of a book update the strategies are waiting for."""
        self.lead_stream = feeds.BinanceFuturesStream(
            {a: feeds.BINANCE_SYMBOLS[a] for a in self.by_asset if a in feeds.BINANCE_SYMBOLS},
            self._on_futures, min_interval=self.EXCHANGE_GAP)
        asyncio.run(self.lead_stream.run())

    async def _stream_main(self):
        self._loop = asyncio.get_running_loop()
        self.prices = feeds.ChainlinkStream({a: f"{a}/usd" for a in self.by_asset}, self._on_price,
                                            {a: f"{a}usdt" for a in self.by_asset},
                                            lambda asset, ts, price: self._on_fast("relay", asset, ts, price))
        self.exchanges = []
        if self.cfg.exchange_feeds:
            self.exchanges = [
                # (each coin's price passed on every 20 ms at most: in a fast move the nowcast, which the
                # strategies read, stays at most 20 ms behind the exchange, not 50)
                feeds.BinanceStream({a: feeds.BINANCE_SYMBOLS[a] for a in self.by_asset if a in feeds.BINANCE_SYMBOLS},
                                    self._on_fast, min_interval=self.EXCHANGE_GAP),
                feeds.CoinbaseStream({a: feeds.COINBASE_SYMBOLS[a] for a in self.by_asset if a in feeds.COINBASE_SYMBOLS},
                                     self._on_fast, min_interval=self.EXCHANGE_GAP),
            ]
        self.books = feeds.BookStream(self._on_book, self._on_trade)
        self.health.books_spent = lambda: self.books.spent
        self._dirty, self._wake = {}, asyncio.Event()
        extra = []
        if self.stocks:
            self.stocks.stream = stocks.EquityStream(self.stocks.on_price)
            extra.append(self.stocks.stream.run())
        await asyncio.gather(self.prices.run(), self.books.run(), self._heartbeat(), self._evaluator(),
                             *(x.run() for x in self.exchanges), *extra)

    # Updates are applied the moment they arrive (cheap); evaluating a market against
    # them is not cheap and is batched instead. A burst of a hundred book changes then
    # costs one evaluation on the newest state, not a hundred on ever staler ones, so
    # the event loop never builds a backlog.
    def _mark(self, tracker):
        self._dirty.setdefault(tracker, time.time())  # when the oldest unhandled update arrived
        self._wake.set()

    async def _evaluator(self):
        while not self._stop.is_set():
            await self._wake.wait()
            self._wake.clear()
            # Real money's markets at once: the wait for a burst is for the simulation and the lab, never
            # for an order racing others to the same shares (one more pass on them if the burst goes on).
            for tracker in [t for t in self._dirty if t.live_rules]:
                arrived = self._dirty.pop(tracker)
                self._evaluate(tracker, time.time())
                done = time.time()
                self.health.record_latency(done, done - arrived)
            await asyncio.sleep(0.02)  # let the rest of the burst arrive
            dirty, self._dirty = self._dirty, {}
            now = time.time()
            for tracker, arrived in dirty.items():
                self._evaluate(tracker, now)
                done = time.time()
                self.health.record_latency(done, done - arrived)

    def _on_price(self, asset, ts, price):
        self.health.count("chainlink")
        for tracker in self.by_asset.get(asset, ()):
            self._guard(tracker.key, tracker.on_price, ts, price)
            self._mark(tracker)

    def _on_fast(self, source, asset, ts, price):
        self.health.count(source)
        if source in ("binance", "coinbase"):
            self.leads.add(source, asset, price)
            fb = getattr(self, "fairbot", None)
            if fb is not None:  # (1.605, FairBot's fix 2.2: its spot from the streams, under 0.3 s old; cheap, no lock)
                fb.on_spot(str(asset).upper(), price, source)
        self.health.fast_seen(source, asset)
        for tracker in self.by_asset.get(asset, ()):
            tracker.on_fast(ts, price, source)
            self._mark(tracker)

    def _on_book(self, token):
        self.health.count("book")
        tracker = self.token_owner.get(token)
        if tracker:
            self._mark(tracker)

    def _evaluate(self, tracker, now=None):
        market = tracker.market
        t0 = time.perf_counter()
        up = self.books.get(market["up_token"]) if market else None
        down = self.books.get(market["down_token"]) if market else None
        self._guard(tracker.key, tracker.evaluate, now or time.time(), up, down)
        self.health.decided += time.perf_counter() - t0

    BOOKS_AFTER_OWNER = 1200  # seconds a market's books stay on after the owner looked at it or traded on it by hand

    def _wants_books(self, t, now):
        """Does this market's order book have to be followed? Always while the lab is open. Closed: only a market a
        rule trades on (the simulation's, real money's, the lab's few), or one the owner just looked at or traded on by
        hand. 19.11.2026: five thousand book updates a second came for fourteen markets, half of them with no rule at
        all, and the trading loop, on a fifth of the processor, was seconds behind on the ones that matter."""
        if not self.lab_closed():
            return True
        return bool(t.main or t.variants or t.live_rules) or now < getattr(t, "books_until", 0.0)

    async def _heartbeat(self):
        """Four times a second: keep time-based numbers moving, fetch upcoming markets, track subscriptions."""
        while not self._stop.is_set():
            now = time.time()
            tokens, owners = set(), {}
            for t in self.trackers:
                self._evaluate(t, now)
                if t.window is not None and t.market is None and now - t.last_lookup >= 10:
                    self._lookup_async(t, t.window)
                nxt = t.prefetch_due(now)
                if nxt is not None:
                    t.last_prefetch = now
                    self.pool.submit(self._guard, t.key, t.prefetch, nxt)
                # Subscribe to the current and the next window, so the switch at the
                # window boundary needs no new connection.
                for m in (t.market, t.next_market) if self._wants_books(t, now) else ():
                    if m:
                        for token in (m["up_token"], m["down_token"]):
                            tokens.add(token)
                            owners[token] = t
            self.token_owner = owners
            if self.stocks:
                self.stocks.closed = self.lab_closed()  # (the owner's switch closes the lab's stocks too)
                tokens |= self.stocks.tokens(now)
                self._guard("stocks", self.stocks.evaluate, now, self.books.get)
            self.books.set_tokens(tokens)
            for stream in self.exchanges:
                stream.flush()
            before = time.time()
            await asyncio.sleep(0.25)
            after = time.time()
            # Waking late means the loop was busy: the first sign of a backlog.
            self.health.record_loop_lag(after, max(0.0, after - before - 0.25))

    # The main strategy: which rule trades which market. Starts as the configured rule on
    # cfg.assets x cfg.window_minutes; the owner can promote proven lab rules into it.
    def _json_setting(self, key, default):
        try:
            return json.loads(self.store.get_setting(key) or "null") or default
        except ValueError:
            return default

    def base_strategies(self):
        """The original strategies the system started with (the "iron" ones): the configured
        rule on each configured market."""
        return [{"asset": a, "minutes": self.cfg.window_minutes, "since": 0.0,
                 "variant": lab.Variant(self.cfg.min_edge, self.cfg.min_seconds_left, self.cfg.max_seconds_left,
                                        self.cfg.resolution).key} for a in self.cfg.assets]

    def _list_setting(self, key):
        """A stored list, or None when never stored. (An empty list is a real choice: every
        strategy taken out. _json_setting would read it as "never stored".)"""
        raw = self.store.get_setting(key)
        try:
            value = json.loads(raw) if raw else None
        except ValueError:
            return None
        return value if isinstance(value, list) else None

    def main_strategies(self):
        stored = self._list_setting("main_strategies")
        return self.base_strategies() if stored is None else stored

    def _rules_by_market(self, main, mode="sim"):
        """The rules that trade, by market (a paused one stays listed but doesn't trade), each with
        the risk/reward filter in force there: the owner's for the whole mode (money strip), or
        the one set on this strategy (by the research or by the owner)."""
        over = self._money_overrides()[mode].get("rr") if hasattr(self, "store") else None
        exact = self.lab_exact()[mode] if hasattr(self, "store") else False
        sim = {}
        if mode == "live" and hasattr(self, "store") and self.live_mirror():
            # (as the simulation: its filter, for every strategy that runs there too)
            over = self._money_overrides()["sim"].get("rr")
            sim = {(x["asset"], x["minutes"], x["variant"]): x for x in self.main_strategies()}
        rules = {}
        for m in main:
            if not m.get("paused"):
                src = sim.get((m["asset"], m["minutes"], m["variant"]), m)
                ratio = float(over) if over is not None else float(src.get("ratio") or 0.0)
                if exact:
                    ratio = 0.0  # ("exactly like the lab": the rule the lab ran, no filter put on it)
                v = dataclasses.replace(lab.Variant.from_key(m["variant"]), filter_ratio=ratio,
                                        stake=self._strategy_stake(mode, m) if hasattr(self, "store") else 0.0)
                rules.setdefault((m["asset"], m["minutes"]), []).append(v)
        return rules

    # Managing what runs, beyond adding and removing: pause and resume one rule (it stays listed),
    # bring the original strategies back, and give a strategy a name of the owner's.
    def pause_strategy(self, asset, minutes, variant, mode="sim", paused=True):
        main = self.strategies_for(mode)
        hit = [m for m in main if (m["asset"], m["minutes"], m["variant"]) == (asset, minutes, variant)]
        if not hit:
            raise ValueError("האסטרטגיה הזאת לא רצה שם")
        for m in hit:
            m["paused"] = bool(paused)
        self._save_version(main, f"{'הושהתה' if paused else 'חזרה לפעול'}: {asset.upper()} {minutes}m: {lab.describe(variant)}",
                           "pause" if paused else "resume", mode=mode)
        self._save_for(mode, main, reset_readiness=False)

    def restore_base(self, mode="sim"):
        """Bring the original strategies back where they are missing or paused."""
        main = self.strategies_for(mode)
        changed = []
        for b in self.base_strategies():
            key = (b["asset"], b["minutes"], b["variant"])
            found = [m for m in main if (m["asset"], m["minutes"], m["variant"]) == key]
            self._set_deleted(key, False)
            if not found:
                main.append(dict(b, since=time.time()))
                self._set_removed(mode, key, False)
                changed.append(b)
            elif any(m.get("paused") for m in found):
                for m in found:
                    m["paused"] = False
                changed.append(b)
        if not changed:
            raise ValueError("האסטרטגיות הבסיסיות כבר רצות")
        self._save_version(main, "החזרת האסטרטגיות הבסיסיות", "restore", mode=mode)
        self._save_for(mode, main)

    def strategy_lab(self):
        """The lab's numbers for every strategy the owner manages (connected, taken out, or an
        original one), wherever it ranks: the trading tabs show them like the lab does."""
        keys = {(m["asset"], m["minutes"], m["variant"]) for mode in ("sim", "live") for m in self.strategies_for(mode)}
        keys |= {tuple(k) for ks in self.removed_strategies().values() for k in ks}
        keys |= {(b["asset"], b["minutes"], b["variant"]) for b in self.base_strategies()}
        fields = ("bets", "wins", "pnl", "paid", "roi", "roi_pessimistic", "roi_optimistic", "status", "next",
                  "oos_bets", "oos_roi", "oos_pessimistic", "candidate_since", "rule", "family")
        return {_key(b["asset"], b["minutes"], b["variant"]): {k: b.get(k) for k in fields}
                for b in (self.lab or {}).get("board", []) if (b["asset"], b["minutes"], b["variant"]) in keys}

    def strategy_names(self):
        return self._json_setting("strategy_names", {})

    # Stars (the owner, 30.10.2026): a mark on a strategy, anywhere strategies are shown, to find it again and to
    # filter by. Only that: it changes nothing in how it trades.
    def starred(self):
        return self._json_setting("strategy_stars", [])

    def set_star(self, asset, minutes, variant, on):
        key = f"{asset}|{int(minutes)}|{variant}"
        stars = [k for k in self.starred() if k != key] + ([key] if on else [])
        self.store.set_setting("strategy_stars", json.dumps(stars))

    # The owner's two of 30.10.2026: the workshop's versions of the winning strategy (BTC 5m, 12 points in the last
    # two minutes) that beat it, named and starred once.
    WINNERS = (("btc", 5, "twap|0.12|10-120|r0.3", "שיפור מנצחת 1"), ("btc", 5, "twap|0.14|10-120", "שיפור מנצחת 2"))

    def _seed_winners(self):
        if self.store.get_setting("winners_seeded"):
            return
        if not set(v for _, _, v, _ in self.WINNERS) <= set(self._refine_keys("btc", 5)):
            return  # (only where the workshop on the winner runs: the owner's server)
        names = self.strategy_names()
        for a, m, v, name in self.WINNERS:
            if f"{a}|{m}|{v}" not in names:
                self.set_strategy_name(a, m, v, name)
            self.set_star(a, m, v, True)
        self.store.set_setting("winners_seeded", "1")

    def set_strategy_name(self, asset, minutes, variant, name):
        names = self.strategy_names()
        name = str(name or "").strip()[:40]
        key = f"{asset}|{int(minutes)}|{variant}"
        if name:
            names[key] = name
        else:
            names.pop(key, None)
        self.store.set_setting("strategy_names", json.dumps(names, ensure_ascii=False))

    # Counting afresh: the simulation's or the lab's results (win rate, profit, return, and the lab's
    # stages) from a moment the owner picks, so strategies are judged on what happens from then on.
    # Nothing is deleted (the research on amounts and filters still uses every trade); going back
    # to all the data is one click.
    # Starting over, a page at a time: the simulation, and each part of the lab (crypto, stocks,
    # both sides, the last minute) counts its results from its own moment; the others keep theirs.
    COUNT_AREAS = {"sim": None, "lab": "main", "stocks": None, "pair": "pair", "end": "end", "maker": "maker"}

    def count_since(self):
        since = self._json_setting("count_since", {})
        if "lab" in since and not self.store.get_setting("count_since_pages"):
            # (once: "lab" used to mean the whole lab, so its other parts keep that moment)
            for area in ("stocks", "pair", "end", "maker"):
                since.setdefault(area, since["lab"])
            self.store.set_setting("count_since", json.dumps(since))
            self.store.set_setting("count_since_pages", "1")
        return since

    def set_count_since(self, area, fresh):
        if area not in self.COUNT_AREAS:
            raise ValueError("אזור לא מוכר")
        # Only the page's win rate, profit / loss and return per dollar count from then on; the
        # strategies keep every trade, their counts and their stages (the research goes on).
        since, fam = self.count_since(), self.COUNT_AREAS[area]
        if fresh:
            since[area] = time.time()
        else:
            since.pop(area, None)
        self.store.set_setting("count_since", json.dumps(since))
        if self.stocks:
            self.stocks.count_since = float(since.get("stocks") or 0)
        log.warning("Counting %s %s", area, "afresh from now" if fresh else "over all the data again")
        if fam:
            self._refresh_lab_soon()

    def _restore_candidates(self):
        """Once: starting over used to set a lab page's stages aside too. They come back, with the
        moment each strategy became a candidate (so its test on new data keeps its trades)."""
        held = [k for (k,) in self.store._x("SELECT key FROM settings WHERE key LIKE 'lab_candidates_before_%'")]
        if held:
            stored = self._json_setting("lab_candidates", {})
            for k in held:
                stored.update(self._json_setting(k, {}))
                self.store.set_setting(k, None)
            self.store.set_setting("lab_candidates", json.dumps(stored))
            log.warning("Lab: the stages set aside by starting over are back (%d settings)", len(held))

    def lab_since(self):
        """Each lab family's own starting moment, for the lab ranking."""
        since = self.count_since()
        return {fam: since.get(area) for area, fam in self.COUNT_AREAS.items() if fam}

    TWIN_GAP = 30  # seconds between counts of the same-period comparison

    def strategy_twins(self, db):
        """Each strategy that runs in the simulation or with real money, side by side with its lab
        twin over the same period (from its first trade there): the lab's figures on a card cover
        its whole history, including what got it picked, so only the same period says whether it
        stopped working (the lab loses too) or runs differently there (the lab still wins).
        Counted at most every TWIN_GAP seconds."""
        hit = self.__dict__.get("_twin_cache")
        if hit and time.time() - hit[0] < self.TWIN_GAP:
            return hit[1]
        out, cards = {"paper": {}, "live": {}}, self.card_since()
        for mode, db_mode in (("sim", "paper"), ("live", "live")):
            for a, m, v in {(x["asset"], x["minutes"], x["variant"]) for x in self.strategies_for(mode)}:
                first = db.execute("SELECT MIN(ts) FROM bets WHERE mode = ? AND asset = ? AND minutes = ? AND variant = ?"
                                   " AND status = 'filled'", (db_mode, a, m, v)).fetchone()[0]
                if first is None:
                    continue
                side = {who if who == "lab" else "here": self._twin_side(db, who, a, m, v, first) for who in ("lab", db_mode)}
                # (the card's own figures from the owner's reset, when he reset it: only what the card shows)
                reset = cards.get(db_mode, {}).get(_key(a, m, v))
                if reset and reset > first:
                    side.update(shown=self._twin_side(db, db_mode, a, m, v, reset), shown_since=reset)
                out[db_mode][_key(a, m, v)] = dict(side, since=first)
        self._twin_cache = (time.time(), out)
        return out

    def _twin_side(self, db, who, a, m, v, since):
        rows = [tuple(r) for r in db.execute(
            "SELECT pnl, cost + fee FROM bets WHERE mode = ? AND asset = ? AND minutes = ? AND variant = ?"
            " AND status = 'filled' AND pnl IS NOT NULL AND ts >= ? ORDER BY ts", (who, a, m, v, since))]
        pnl, paid = sum(x for x, _ in rows), sum(y for _, y in rows)
        roi, low = lab.money_weighted(rows, self.cfg.lab_z) if rows else (None, None)
        return {"settled": len(rows), "wins": sum(1 for x, _ in rows if x > 0), "pnl": pnl,
                "roi": pnl / paid if paid else None,
                # (like the lab's: with only a handful of trades a pessimistic figure means nothing)
                "roi_pessimistic": low if len(rows) >= self.cfg.dash_min_bets else None}

    # A strategy card's figures from now (the owner, 29.10.2026): its return, pessimistic return, win rate, trades
    # and profit start over on the card only. Nothing is deleted: every trade stays in the data, and everything
    # else (the comparison with the lab, the research, the exports) keeps using all of them.
    def card_since(self):
        return self._json_setting("card_since", {})

    def set_card_since(self, mode, asset, minutes, variant, fresh=True):
        db_mode = {"sim": "paper", "live": "live"}.get(mode)
        if not db_mode:
            raise ValueError("bad request")
        C = self.card_since()
        if fresh:
            C.setdefault(db_mode, {})[_key(asset, int(minutes), variant)] = time.time()
        else:
            C.get(db_mode, {}).pop(_key(asset, int(minutes), variant), None)
        self.store.set_setting("card_since", json.dumps(C))
        self.__dict__.pop("_twin_cache", None)
        return C

    PRICE_GROUPS = (0.0, 0.05, 0.10, 0.20, 0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90, 0.95, 1.0001)

    CHANCE_GROUPS = (0.0, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 1.0001)

    def price_groups(self, mode, by="price"):
        groups = self._price_groups_raw(mode, by)
        return {"mode": mode, "by": by, "groups": groups, "trades": sum(g["trades"] for g in groups),
                "pnl": sum(g["pnl"] for g in groups)}

    def _price_groups_raw(self, mode, by="price"):
        """Every settled trade (a strategy's round: all its buys in that round, as its card shows it) by
        the price a share cost on average, or (by "chance") by our model's chance for the side when it
        went in: per group, how many trades, how many won, the money made, the average, the biggest win
        and loss, the price paid on average. mode: sim / live / lab (every lab strategy's)."""
        if mode not in ("sim", "live", "lab") or by not in ("price", "chance"):
            raise ValueError("bad request")
        db = connect(self.cfg.db_path)
        try:
            rows = db.execute("SELECT variant, asset, minutes, window_start, SUM(shares), SUM(cost), SUM(cost + fee), SUM(pnl),"
                              " SUM(pnl IS NULL), SUM(fair_prob * shares), SUM(fair_prob IS NULL) FROM bets WHERE mode = ?"
                              " AND status = 'filled' GROUP BY variant, asset, minutes, window_start",
                              ({"live": "live", "lab": "lab"}.get(mode, "paper"),)).fetchall()
        finally:
            db.close()
        edges = self.PRICE_GROUPS if by == "price" else self.CHANCE_GROUPS
        groups = [{"lo": lo, "hi": min(hi, 1.0), "trades": 0, "wins": 0, "pnl": 0.0, "paid": 0.0, "best": None, "worst": None,
                   "shares": 0.0, "cost": 0.0} for lo, hi in zip(edges, edges[1:])]
        for _v, _a, _m, _w, shares, cost, paid, pnl, open_, fair_sh, no_fair in rows:
            if open_ or not shares or pnl is None:
                continue  # (not settled yet)
            if by == "chance" and (no_fair or fair_sh is None):
                continue  # (no chance recorded)
            price = cost / shares if by == "price" else min(fair_sh / shares, 1.0)
            g = next(g for g, hi in zip(groups, edges[1:]) if price < hi)
            g["shares"] += shares
            g["cost"] += cost
            g["trades"] += 1
            g["wins"] += pnl > 0
            g["pnl"] += pnl
            g["paid"] += paid or 0
            g["best"] = pnl if g["best"] is None else max(g["best"], pnl)
            g["worst"] = pnl if g["worst"] is None else min(g["worst"], pnl)
        for g in groups:
            n = g["trades"]
            g.update(win_rate=g["wins"] / n if n else None, avg=g["pnl"] / n if n else None,
                     roi=g["pnl"] / g["paid"] if g["paid"] else None, avg_price=g["cost"] / g["shares"] if g["shares"] else None)
        return groups

    def strategy_diff(self, mode, asset, minutes, variant, against="lab"):
        """Why a strategy runs differently here than in the lab: from its first trade here, round by
        round, the rounds both entered, only here, only in the lab; in the rounds both entered, the
        price a share and the dollars a trade each paid, and what each made per dollar; what the rest
        made; and the settings that differ (the amount, the market mix, the extra entries, the lab's
        entry times). against="sim" (real money only): the same, against the simulation instead of the lab (the
        owner, 30.10.2026: "the simulation isn't like real money")."""
        if mode not in ("sim", "live") or against not in ("lab", "sim") or (against == "sim" and mode != "live"):
            raise ValueError("bad request")
        db_mode, minutes = ("live" if mode == "live" else "paper"), int(minutes)
        other = "paper" if against == "sim" else "lab"
        db = connect(self.cfg.db_path)
        try:
            first = db.execute("SELECT MIN(ts) FROM bets WHERE mode = ? AND asset = ? AND minutes = ? AND variant = ?"
                               " AND status = 'filled'", (db_mode, asset, minutes, variant)).fetchone()[0]
            if first is None:
                raise ValueError("לאסטרטגיה אין עדיין טריידים כאן")
            rounds = {}
            for who in (db_mode, other):
                for ws, status, shares, cost, paid, pnl in db.execute(
                        "SELECT window_start, status, shares, cost, cost + fee, pnl FROM bets WHERE mode = ? AND asset = ?"
                        " AND minutes = ? AND variant = ? AND ts >= ?", (who, asset, minutes, variant, first)):
                    r = rounds.setdefault(ws, {}).setdefault("lab" if who == other else "here",
                                                             {"n": 0, "rejected": 0, "shares": 0.0, "cost": 0.0, "paid": 0.0,
                                                              "pnl": 0.0, "settled": 0})
                    if status != "filled":
                        r["rejected"] += 1
                        continue
                    r["n"] += 1
                    r["shares"] += shares or 0
                    r["cost"] += cost or 0
                    r["paid"] += paid or 0
                    if pnl is not None:
                        r["pnl"] += pnl
                        r["settled"] += 1
        finally:
            db.close()
        filled = lambda r, who: r.get(who) and r[who]["n"] > 0
        both = [r for r in rounds.values() if filled(r, "here") and filled(r, "lab")]
        only_here = [r for r in rounds.values() if filled(r, "here") and not filled(r, "lab")]
        only_lab = [r for r in rounds.values() if filled(r, "lab") and not filled(r, "here")]

        def summary(rs, who):
            n = sum(r[who]["n"] for r in rs)
            shares, cost, paid, pnl = (sum(r[who][k] for r in rs) for k in ("shares", "cost", "paid", "pnl"))
            settled_paid = sum(r[who]["paid"] for r in rs if r[who]["settled"])
            return {"rounds": len(rs), "trades": n, "price": cost / shares if shares else None,
                    "per_trade": paid / n if n else None, "pnl": pnl, "roi": pnl / settled_paid if settled_paid else None}
        rule = lab.Variant.from_key(variant)
        mine = next((m for m in self.strategies_for(mode) if (m["asset"], m["minutes"], m["variant"]) == (asset, minutes, variant)), {})
        t = next((t for t in self.trackers if (t.asset, t.minutes) == (asset, minutes)), None)
        times = self.lab_times()
        sim = next((m for m in self.strategies_for("sim") if (m["asset"], m["minutes"], m["variant"]) == (asset, minutes, variant)), {})
        return {
            "since": first, "against": against,
            "both": {"here": summary(both, "here"), "lab": summary(both, "lab")},
            "only_here": summary(only_here, "here"), "only_lab": summary(only_lab, "lab"),
            "rejected": {"here": sum(r["here"]["rejected"] for r in rounds.values() if r.get("here")),
                         "lab": sum(r["lab"]["rejected"] for r in rounds.values() if r.get("lab"))},
            "settings": {
                "stake_here": (mine.get("stake") or (self.live.stake() if mode == "live" else self.sim_limits()["stake"])),
                "stake_lab": (sim.get("stake") or self.sim_limits()["stake"]) if against == "sim" else self.cfg.stake_usd,
                "entries": lab.entries(rule),
                "blend": bool(t and t.blend and (t.blend_live if mode == "live" else t.blend_sim)),
                "copies": (t.live_copies if mode == "live" else t.sim_copies) if t else None,
                "lab_runs_it": times is None or lab.time_group(variant) in times,
            },
        }

    def strategy_results(self, db):
        """Each strategy's own record in the simulation and in real money, by (asset, minutes, rule),
        on every trade (starting over resets only the page's headline money figures)."""
        out = {}
        since = {"paper": 0, "live": 0}
        for mode in ("paper", "live"):
            out[mode] = {f"{a}|{m}|{v}": {"bets": n, "settled": s, "wins": w, "pnl": pnl, "paid": paid}
                         for a, m, v, n, s, w, pnl, paid in db.execute(
                             "SELECT asset, minutes, variant, COUNT(*), COUNT(pnl), SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END),"
                             " COALESCE(SUM(pnl), 0), COALESCE(SUM(CASE WHEN pnl IS NOT NULL THEN cost + fee END), 0)"
                             " FROM bets WHERE mode = ? AND status = 'filled' AND minutes > 0 AND ts >= ?"
                             " GROUP BY asset, minutes, variant", (mode, since[mode])).fetchall()}
        return out

    # The owner's own entries, from a running round's card ("add to this trade"), in the simulation
    # or with real money alike. Kept under their own strategy, so they are followed apart and never
    # counted in a rule's record (nor in the model's calibration: the owner chose them, not the model).
    MANUAL = "manual"
    MANUAL_MIN_LEFT = 5  # seconds: closer to the close than this, no entry

    def _manual_round(self, asset, minutes, window_start):
        """The running round the owner's card shows: (its market, now, seconds left), or why not."""
        now = time.time()
        t = next((t for t in self.trackers if t.asset == asset and t.minutes == int(minutes)), None)
        if t is not None:
            t.books_until = now + self.BOOKS_AFTER_OWNER  # (the owner is on this market: its books stay followed)
        if t is None or t.window != int(window_start) or not t.market:
            raise ValueError("הסבב הזה כבר נסגר")
        return t, now, t.window + t.window_seconds - now

    def _manual_asks(self, t, side, now):
        token = t.market["up_token"] if side == "up" else t.market["down_token"]
        book = self.books.get(token) if self.books else (*t.api.order_book(token), now)
        return list((book[1] if book else None) or [])

    # The owner closing a running round early, from its card: everything held in it (both sides,
    # every strategy) sold back to the book at what buyers pay now, after the taker fee. The trades
    # keep their record with the profit or loss of the sale (winner "sold": the round's result no
    # longer settles them, nor do they teach the model's calibration).
    def _held(self, mode, t):
        rows = self.store._x("SELECT id, side, shares, cost + fee FROM bets WHERE mode = ? AND status = 'filled'"
                             " AND pnl IS NULL AND winner IS NULL AND asset = ? AND minutes = ? AND window_start = ?",
                             ("live" if mode == "live" else "paper", t.asset, t.minutes, t.window))
        held = {}
        for bet_id, side, shares, paid in rows:
            h = held.setdefault(side, {"ids": [], "shares": 0.0, "paid": 0.0, "by_id": {}})
            h["ids"].append(bet_id)
            h["shares"] += shares
            h["paid"] += paid
            h["by_id"][bet_id] = (shares, paid)
        return held

    def _sale(self, t, side, shares, now):
        """Selling `shares` of `side` to the bids now: (dollars after the fee, the lowest price taken,
        shares the book takes)."""
        token = t.market["up_token"] if side == "up" else t.market["down_token"]
        book = self.books.get(token) if self.books else (*t.api.order_book(token), now)
        got = gross = fee = 0.0
        low = None
        for price, size in sorted((book[0] if book else None) or [], reverse=True):
            if got >= shares - 1e-9:
                break
            take = min(size, shares - got)
            got, gross, low = got + take, gross + take * price, price
            fee += take * taker_fee_per_share(price, t.market_cfg.fee_rate, t.market_cfg.fee_exponent)
        return gross - fee, low, got

    def close_quote(self, mode, asset, minutes, window_start):
        if mode not in ("sim", "live"):
            raise ValueError("bad request")
        t, now, seconds_left = self._manual_round(asset, minutes, window_start)
        held, sides = self._held(mode, t), {}
        for side, h in held.items():
            value, low, takes = self._sale(t, side, h["shares"], now)
            sides[side] = {"shares": h["shares"], "paid": h["paid"], "value": value, "low": low,
                           "book_takes": takes, "whole": takes >= h["shares"] - 1e-6}
        paid = sum(h["paid"] for h in held.values())
        value = sum(x["value"] for x in sides.values())
        return {"now": now, "end": t.window + t.window_seconds, "seconds_left": seconds_left, "sides": sides,
                "paid": paid, "value": value, "pnl_now": value - paid,
                "if_up": held.get("up", {}).get("shares", 0.0) - paid, "if_down": held.get("down", {}).get("shares", 0.0) - paid,
                "open": seconds_left >= self.MANUAL_MIN_LEFT and bool(held) and all(x["whole"] for x in sides.values())}

    def close_round(self, mode, asset, minutes, window_start):
        if mode == "sim":
            t = self._manual_round(asset, minutes, window_start)[0]
            if self.mirror_of(t) and self._held_live(t) and self._held("live", t):
                try:
                    self.close_round("live", asset, minutes, window_start)
                except ValueError as e:
                    raise ValueError(f"בכסף אמיתי זה לא נסגר, ולכן גם בסימולציה לא: {e}")
        q = self.close_quote(mode, asset, minutes, window_start)
        if not q["sides"]:
            raise ValueError("אין מה לסגור בסבב הזה")
        if q["seconds_left"] < self.MANUAL_MIN_LEFT:
            raise ValueError(f"נשארו פחות מ-{self.MANUAL_MIN_LEFT} שניות לסבב")
        t, now, _ = self._manual_round(asset, minutes, window_start)
        held, total = self._held(mode, t), 0.0
        for side, h in held.items():
            x = q["sides"][side]
            if not x["whole"]:
                raise ValueError(f"בספר יש עכשיו קונים רק ל-{x['book_takes']:.1f} מתוך {h['shares']:.1f} המניות")
            if mode == "live":
                token = t.market["up_token"] if side == "up" else t.market["down_token"]
                status, got, sold, error = self.live.sell(token, h["shares"], x["low"])
                if status != "filled":
                    raise ValueError("פולימרקט לא ביצעה את המכירה: " + reject_reason(error))
            else:
                got = x["value"]
            for bet_id in h["ids"]:  # the sale's dollars shared by the shares each trade held
                shares, paid = h["by_id"][bet_id]
                self.store._x("UPDATE bets SET winner = 'sold', pnl = ? WHERE id = ?",
                              (got * shares / h["shares"] - paid, bet_id))
            total += got
        pnl = total - sum(h["paid"] for h in held.values())
        log.warning("CLOSED %s %s early: got $%.2f, %+.2f", mode.upper(), t.key.upper(), total, pnl)
        return {"ok": True, "got": total, "pnl": pnl}

    # The approval mode: a round of the simulation (what its strategies, and the owner's additions,
    # hold in it) offered on its card, and bought with real money on the owner's click, on the same
    # terms or not at all:
    # - the terms are the simulation's, read here from its trades (never taken from the page);
    # - the same trade: the shares of each side in the same proportion, so the round makes, per dollar,
    #   what the simulation's makes if Up wins and if Down wins. That table depends only on the round's
    #   average price a share (the card's "average price"), which must be within APPROVE_SLIP of the
    #   simulation's, dearer or cheaper (a round much cheaper now is not a bargain but another trade:
    #   the market moved against it);
    # - real money's amount, or more when a side would be under Polymarket's least order (shares and
    #   dollars): the smallest copy that keeps the proportion, said on the button before the click;
    # - every side or none: checked whole before anything is sent; the orders go one after the other
    #   (the one with the least room first), and if a later one fails, the ones in are sold back;
    # - what the owner confirmed must still be the simulation's terms when the order goes;
    # - once a round: a round already held with real money isn't offered again.
    APPROVE_SLIP = 0.02
    MIN_BUY_USD = 1.0  # Polymarket refuses a marketable buy under a dollar

    @staticmethod
    def _legs(side=None, price=None, legs=None):
        """[(side, price, weight)], one a side: the round's terms as the page saw them."""
        raw = legs if legs else [{"side": side, "price": price, "weight": 1}]
        out = {}
        for leg in raw:
            sd, pr, w = leg.get("side"), float(leg.get("price")), float(leg.get("weight") or 0)
            if sd not in ("up", "down") or not 0 < pr < 1 or w < 0:
                raise ValueError("bad request")
            out[sd] = (sd, pr, w)
        if not out or not sum(w for _, _, w in out.values()):
            raise ValueError("bad request")
        return sorted(out.values())

    def _sim_legs(self, t):
        """The simulation's terms for a running round: [(side, average price, dollars in it, shares)]."""
        rows = self.store._x("SELECT side, SUM(shares), SUM(cost), SUM(cost + fee) FROM bets WHERE mode = 'paper'"
                             " AND status = 'filled' AND pnl IS NULL AND winner IS NULL AND asset = ? AND minutes = ?"
                             " AND window_start = ? AND side IN ('up', 'down') GROUP BY side ORDER BY side",
                             (t.asset, t.minutes, t.window))
        legs = [(side, round(cost / shares, 4), paid, shares) for side, shares, cost, paid in rows if shares and shares > 0]
        if not legs:
            raise ValueError("לסימולציה אין כלום בסבב הזה")
        return legs

    @staticmethod
    def _same_terms(a, b):
        """Two sets of legs are the same trade: the same sides, each at the same price (to half a cent)
        and with the same share of the money (to 3 points)."""
        if [x[0] for x in a] != [x[0] for x in b]:
            return False
        wa, wb = sum(x[2] for x in a), sum(x[2] for x in b)
        return all(abs(x[1] - y[1]) <= 0.005 and abs(x[2] / wa - y[2] / wb) <= 0.03 for x, y in zip(a, b))

    def _held_live(self, t):
        return self.store._x("SELECT COUNT(*) FROM bets WHERE mode = 'live' AND status = 'filled' AND asset = ?"
                             " AND minutes = ? AND window_start = ?", (t.asset, t.minutes, t.window))[0][0]

    def _walk(self, t, side, shares, now):
        """Buying `shares` of `side` from the book now: (shares it has, cost, fee, the dearest price taken,
        the cheapest price on offer, dollars on offer up to that dearest price)."""
        book = sorted(self._manual_asks(t, side, now))
        got = cost = fee = 0.0
        top = None
        for price, size in book:
            if got >= shares - 1e-9:
                break
            take = min(size, shares - got)
            got, cost, top = got + take, cost + take * price, price
            fee += take * taker_fee_per_share(price, t.market_cfg.fee_rate, t.market_cfg.fee_exponent)
        best = book[0][0] if book else None
        room = sum(p * s for p, s in book if top is not None and p <= top + 1e-9)
        return got, cost, fee, top, best, room

    def _approve_plan(self, t, legs, now, seconds_left, ratio=None):
        """The real-money copy of the simulation's round, now: {"fills": [(fill, amount, room)] (the one
        with the least room first), "total", "avg", "sim_avg", "if": {side: what it makes if it wins},
        "legs": per side}, or why not. ratio: the copy's size as a share of the simulation's (taking
        over a round); by default real money's amount, grown to Polymarket's least orders."""
        if self._held_live(t):
            raise ValueError("כבר נכנסת לסבב הזה בכסף אמיתי")
        if seconds_left < self.MANUAL_MIN_LEFT:
            raise ValueError(f"נשארו פחות מ-{self.MANUAL_MIN_LEFT} שניות לסבב")
        sim_paid, sim_shares = sum(x[2] for x in legs), sum(x[3] for x in legs)
        sim_avg = sim_paid / sim_shares
        least = (t.market or {}).get("min_order_size", 0) or 0
        # The copy's size: real money's amount, grown so that every side is an order Polymarket takes.
        k = self.live.stake() / sim_paid if ratio is None else ratio
        for side, price, paid, shares in legs:
            best = min((p for p, _ in self._manual_asks(t, side, now)), default=None) or price
            need = max(least * 1.02 / shares, self.MIN_BUY_USD * 1.03 / (shares * max(best, 0.001)))
            if ratio is not None and k < need:
                raise ValueError(f"ב-{ratio:.0%} {'עלייה' if side == 'up' else 'ירידה'} יוצאת בכסף אמיתי פחות מהמינימום של"
                                 f" פולימרקט ($1 / {least:g} מניות): צריך לפחות {need:.0%}")
            k = max(k, need)
        out, rows, cost_all = [], [], 0.0
        for side, price, paid, shares in legs:
            want = shares * k
            got, cost, fee, top, best, room = self._walk(t, side, want, now)
            name = "עלייה" if side == "up" else "ירידה"
            if got < want - 1e-6:
                raise ValueError(f"{name}: בספר יש רק {got:.1f} מתוך {want:.1f} מניות")
            amount = math.ceil((cost + fee) * 100) / 100
            fill = Fill(side=side, fair_prob=0.0, best_ask=best, avg_price=cost / got, shares=got, cost=cost, fee=fee,
                        edge=0.0, limit_price=top)
            out.append((fill, amount, room / amount if amount else 0.0))
            rows.append({"side": side, "shares": got, "amount": amount, "price": cost / got, "best": best, "sim": price})
            cost_all += cost + fee
        total_shares = sum(f.shares for f, _, _ in out)
        avg = cost_all / total_shares
        made = {side: sum(f.shares for f, _, _ in out if f.side == side) - cost_all for side in ("up", "down")}
        if abs(avg - sim_avg) > self.APPROVE_SLIP + 1e-9:
            dearer = avg > sim_avg
            raise ValueError(f"המחיר הממוצע עכשיו {avg * 100:.1f}¢ ובסימולציה {sim_avg * 100:.1f}¢: "
                             + ("המחיר ברח" if dearer else "השוק זז נגד הטרייד, וזה כבר טרייד אחר"))
        return {"fills": sorted(out, key=lambda x: x[2]), "total": cost_all, "avg": avg, "sim_avg": sim_avg,
                "if": made, "legs": rows, "grown": k > self.live.stake() / sim_paid + 1e-9}

    def approve_real(self, asset, minutes, window_start, variant, side=None, price=None, legs=None):
        seen = self._legs(side, price, legs)
        if not self.live.armed():  # (on approval or automatic: the owner's click copies a round either way)
            raise ValueError("המסחר בכסף אמיתי כבוי")
        t, now, seconds_left = self._manual_round(asset, minutes, window_start)
        legs = self._sim_legs(t)
        if not self._same_terms(seen, [(sd, pr, w) for sd, pr, w, _ in legs]):
            raise ValueError("הטרייד בסימולציה השתנה מאז מה שאישרת (או שהדף ישן): שום דבר לא נקנה. בדוק את הכרטיס ולחץ שוב")
        plan = self._approve_plan(t, legs, now, seconds_left)
        return self._execute_plan(t, plan, variant, now, seconds_left)

    def _execute_plan(self, t, plan, variant, now, seconds_left):
        if not self.live.trades("crypto"):
            raise ValueError("המסחר בכסף אמיתי לא פתוח")
        done = []
        for fill, amount, _ in plan["fills"]:
            status = self.live.maybe_trade(now, t.asset, t.minutes, t.window, seconds_left, fill, t.market, t.market_cfg,
                                           "crypto", None, variant, amount, round_stake=amount, approved=True)
            if status != "filled":
                last = self.live.skips[-1] if self.live.skips else None
                why = ("פולימרקט דחתה את ההזמנה: " + reject_reason(self.live.last_error) if status is not None
                       else last["reason"] if last and last["ts"] >= now else "ההזמנה לא נשלחה")
                if done:  # a side is in and this one isn't: not the trade approved, so the side in is sold back
                    names = " ו".join("עלייה" if f.side == "up" else "ירידה" for f in done)
                    try:
                        back = self.close_round("live", t.asset, t.minutes, t.window)
                        undo = f"ולכן {names} נמכרה בחזרה מיד ({back['pnl']:+.2f}$)"
                    except ValueError as e:
                        undo = f"וניסיתי למכור בחזרה את {names} ולא הצלחתי ({e}): היא נשארה בכסף אמיתי, אפשר לסגור מהכרטיס"
                    log.warning("APPROVED %s: %s in, %s failed (%s); %s", t.key.upper(), names, fill.side, why, undo)
                    raise ValueError(f"{'עלייה' if fill.side == 'up' else 'ירידה'} לא נכנסה ({why}), {undo}")
                raise ValueError(why)
            done.append(fill)
            log.warning("APPROVED %s %s %s: $%.2f at %.1fc", t.key.upper(), variant, fill.side.upper(), amount, fill.avg_price * 100)
        return {"status": "filled", "shares": sum(f.shares for f in done), "paid": sum(f.total_paid for f in done),
                "avg_price": sum(f.cost for f in done) / sum(f.shares for f in done),
                "legs": [{"side": f.side, "shares": f.shares, "avg_price": f.avg_price, "paid": f.total_paid} for f in done]}

    def approve_check(self, items):
        """Whether each round offered on the simulation's cards can be copied with real money right now,
        on the same terms as the button (the page asks several times a second): {key: {"ok", "terms":
        the simulation's legs, "legs": per side, "total", "avg", "sim_avg", "if", "grown", "cash",
        "why"}}. Only the books held in memory are read: nothing is sent anywhere."""
        out = {}
        on = self.live.armed() and self.live.trades("crypto")
        cash = self.live._balance[1] if getattr(self.live, "_balance", None) else None  # (the last one read: no request here)
        for it in (items or [])[:20]:
            key = f"{it.get('asset')}|{it.get('minutes')}|{it.get('window_start')}"
            terms = []
            try:
                t, now, left = self._manual_round(str(it["asset"]), int(it["minutes"]), int(it["window_start"]))
                legs = self._sim_legs(t)
                terms = [{"side": sd, "price": pr, "weight": w} for sd, pr, w, _ in legs]
                sim_avg = sum(x[2] for x in legs) / sum(x[3] for x in legs)
                plan = self._approve_plan(t, legs, now, left)
            except (ValueError, KeyError, TypeError) as e:
                out[key] = {"ok": False, "why": str(e), "legs": [], "terms": terms,
                            "sim_avg": sim_avg if terms else None, "cash": cash}
                continue
            why = None if on else "המסחר בכסף אמיתי לא פתוח"
            if why is None and cash is not None and plan["total"] > cash:
                why = f"בארנק ${cash:.2f}, וההעתקה צריכה ${plan['total']:.2f}"
            out[key] = {"ok": why is None, "why": why, "terms": terms, "legs": plan["legs"], "total": plan["total"],
                        "avg": plan["avg"], "sim_avg": plan["sim_avg"], "if": plan["if"], "grown": plan["grown"], "cash": cash}
        return out

    # "Enter by itself as soon as it can" (the owner, 28.10.2026): a simulation round marked on its card is
    # copied to real money the moment the button's own check passes (the price back within APPROVE_SLIP of
    # the simulation's, the book holding the shares, the cash there), checked a few times a second on the
    # books held in memory; faster than a hand. It waits until the round is too near its close.
    AUTO_COPY_GAP = 0.3

    def auto_copies(self):
        now = time.time()
        return {k: v for k, v in self._json_setting("auto_copy", {}).items() if int(k.split("|")[2]) > now - 86400}

    def set_auto_copy(self, asset, minutes, window_start, variant, on):
        key = _key(asset, int(minutes), int(window_start))
        A = self.auto_copies()
        if on:
            if not self.live.armed():
                raise ValueError("המסחר בכסף אמיתי כבוי")
            self._manual_round(asset, int(minutes), int(window_start))  # (still running, or why not)
            A[key] = {"since": time.time(), "variant": str(variant or self.MANUAL), "status": "waiting"}
        else:
            A.pop(key, None)
        self.store.set_setting("auto_copy", json.dumps(A))
        return {k: dict(v, why=self.__dict__.get("_auto_why", {}).get(k)) for k, v in A.items()}

    def _auto_copy_tick(self):
        A = self.auto_copies()
        waiting = {k: v for k, v in A.items() if v["status"] == "waiting"}
        if not waiting:
            return
        why = self.__dict__.setdefault("_auto_why", {})
        changed = False
        for key, v in waiting.items():
            asset, minutes, start = key.split("|")
            try:
                t, now, left = self._manual_round(asset, int(minutes), int(start))
            except ValueError as e:
                v.update(status="expired", why=str(e))
                changed = True
                continue
            if self._held_live(t):
                v.update(status="in", why="כבר בכסף אמיתי")
                changed = True
                continue
            if left < self.MANUAL_MIN_LEFT or not self.live.armed():
                v.update(status="expired", why="הסבב נגמר לפני שהתאפשר" if left < self.MANUAL_MIN_LEFT else "המסחר בכסף אמיתי כובה")
                changed = True
                continue
            try:
                plan = self._approve_plan(t, self._sim_legs(t), now, left)
                cash = self.live._balance[1] if getattr(self.live, "_balance", None) else None
                if cash is not None and plan["total"] > cash:
                    raise ValueError(f"בארנק ${cash:.2f}, וההעתקה צריכה ${plan['total']:.2f}")
            except (ValueError, KeyError, TypeError, ZeroDivisionError) as e:
                why[key] = str(e)  # (still waiting: the reason it can't yet, shown on the card)
                continue
            try:
                done = self._execute_plan(t, plan, v["variant"], now, left)
                v.update(status="in", at=now, paid=done["paid"], avg=done["avg_price"])
                log.warning("AUTO COPY %s: in at %.1fc", key, done["avg_price"] * 100)
            except ValueError as e:
                v.update(status="failed", why=str(e))
            changed = True
        if changed:
            stored = self.auto_copies()
            stored.update({k: A[k] for k in waiting})
            self.store.set_setting("auto_copy", json.dumps(stored))

    # Taking over a round (the approval mode): from then on, every move the owner makes on the
    # simulation's card (adding to a side, closing) is made with real money at the same moment, at
    # `ratio` of the simulation's size: real money's first, and if it can't be done, the simulation's
    # isn't either. So what real money holds is exactly what the owner built, at the same prices.
    # What the round held before (the strategies' entries) comes along only if real money can copy it
    # on the same terms at that moment (copy=True); otherwise real money starts from the owner's moves.
    MIRROR_RATIOS = (1.0, 0.5, 0.25, 0.1, 0.05)

    def mirrors(self):
        now = time.time()
        out = self._json_setting("approval_mirror", {})
        return {k: v for k, v in out.items() if int(k.split("|")[2]) > now - 2 * 86400}

    def mirror_of(self, t):
        return self.mirrors().get(_key(t.asset, t.minutes, t.window))

    def take_over(self, asset, minutes, window_start, ratio, copy=True):
        ratio = float(ratio)
        if ratio not in self.MIRROR_RATIOS:
            raise ValueError("bad request")
        if not self.live.armed():
            raise ValueError("המסחר בכסף אמיתי כבוי")
        if not self.live.trades("crypto"):
            raise ValueError("המסחר בכסף אמיתי לא פתוח")
        t, now, seconds_left = self._manual_round(asset, minutes, window_start)
        if self.mirror_of(t):
            raise ValueError("הטרייד הזה כבר בשליטה שלך")
        if self._held_live(t):
            raise ValueError("כבר נכנסת לסבב הזה בכסף אמיתי")
        if seconds_left < self.MANUAL_MIN_LEFT:
            raise ValueError(f"נשארו פחות מ-{self.MANUAL_MIN_LEFT} שניות לסבב")
        done = None
        if copy:
            plan = self._approve_plan(t, self._sim_legs(t), now, seconds_left, ratio=ratio)
            done = self._execute_plan(t, plan, self.MANUAL, now, seconds_left)
        stored = self.mirrors()
        stored[_key(t.asset, t.minutes, t.window)] = {"ratio": ratio, "since": now, "copied": bool(copy)}
        self.store.set_setting("approval_mirror", json.dumps(stored))
        log.warning("TAKE OVER %s at %.0f%% (%s)", t.key.upper(), ratio * 100, "with the round" if copy else "from now")
        return {"ok": True, "ratio": ratio, "copied": done}

    def _buy_now(self, t, side, amount, now):
        """The fill `amount` dollars of `side` gets from the book now (the whole amount or none)."""
        asks = self._manual_asks(t, side, now)
        if not asks:
            raise ValueError("אין מוכרים בצד הזה עכשיו")
        fair_up = t.snapshot.get("fair_up")
        prob = None if fair_up is None else (fair_up if side == "up" else 1 - fair_up)
        cfg = dataclasses.replace(t.market_cfg, min_edge=-1.0, min_ratio=0.0, max_ratio=0.0, stake_usd=amount)
        shares, cost, fee, top = simulate_buy(asks, amount, prob if prob is not None else 1.0, cfg)
        if shares <= 0 or cost + fee < amount * 0.999:
            raise ValueError(f"בספר יש עכשיו רק ${cost + fee:.2f} בצד הזה, פחות מהסכום")
        return Fill(side=side, fair_prob=prob or 0.0, best_ask=min(p for p, _ in asks), avg_price=cost / shares, shares=shares,
                    cost=cost, fee=fee, edge=(prob or 0.0) - (cost + fee) / shares, limit_price=top), prob

    def _mirror_buy(self, t, m, side, amount, now, seconds_left):
        """Real money's part of an addition on a round taken over: `ratio` of it, now, or why not."""
        real = round(amount * m["ratio"], 2)
        least = (t.market or {}).get("min_order_size", 0) or 0
        fill, _ = self._buy_now(t, side, real, now)
        if real < self.MIN_BUY_USD or fill.shares < least:
            raise ValueError(f"בכסף אמיתי זה יוצא ${real:.2f} ({fill.shares:.1f} מניות), פחות מהמינימום של פולימרקט"
                             f" ($1 / {least:g} מניות): הגדל את הסכום")
        status = self.live.maybe_trade(now, t.asset, t.minutes, t.window, seconds_left, fill, t.market, t.market_cfg,
                                       "crypto", None, self.MANUAL, real, round_stake=real, approved=True)
        if status != "filled":
            last = self.live.skips[-1] if self.live.skips else None
            raise ValueError("בכסף אמיתי זה לא נכנס, ולכן גם בסימולציה לא: " + (
                "פולימרקט דחתה את ההזמנה: " + reject_reason(self.live.last_error) if status is not None
                else last["reason"] if last and last["ts"] >= now else "ההזמנה לא נשלחה"))
        log.warning("MIRROR %s %s: $%.2f real at %.1fc", t.key.upper(), side.upper(), real, fill.avg_price * 100)
        return fill

    MANUAL_OPTIONS = 5  # at most this many amounts offered a side

    def manual_quote(self, mode, asset, minutes, window_start):
        """What the owner can add to a running round right now, a side at a time: a few amounts the
        book can take whole (the strategy's usual amount and its multiples, and all that sits at the
        best price), each with its shares and price, and what the round as a whole then makes if
        Up wins and if Down wins (with what the round holds already). The page asks every second."""
        if mode not in ("sim", "live"):
            raise ValueError("bad request")
        t, now, seconds_left = self._manual_round(asset, minutes, window_start)
        held, paid, paid_side = self._manual_held(mode, t)
        stake = float(self.money()[mode]["stake"]["value"] or 5.0)
        ceiling = self.cfg.live_max_stake_usd if mode == "live" else 10000
        least = t.market.get("min_order_size") or 0
        fair_up = t.snapshot.get("fair_up")
        cfg = dataclasses.replace(t.market_cfg, min_edge=-1.0, min_ratio=0.0, max_ratio=0.0)
        sides = {}
        for side in ("up", "down"):
            asks = sorted(self._manual_asks(t, side, now))
            options = []
            if asks:
                best = asks[0][0]
                at_best = asks[0][1] * (best + taker_fee_per_share(best, cfg.fee_rate, cfg.fee_exponent))
                amounts = sorted({round(stake * k, 2) for k in (1, 2, 4, 10)} | {math.floor(at_best * 100) / 100})
                for amount in amounts:
                    if amount <= 0 or amount > ceiling + 1e-9:
                        continue
                    taken = []
                    shares, cost, fee, top = simulate_buy(asks, amount, 1.0, cfg, taken)
                    if cost + fee < amount * 0.999 or shares < least or cost < self.MIN_BUY_USD or self._crumb(taken):
                        continue  # the book can't take it whole, or under Polymarket's minimum (its dollar: the fee apart)
                    up, down = held["up"] + (shares if side == "up" else 0), held["down"] + (shares if side == "down" else 0)
                    options.append({"amount": amount, "shares": shares, "avg": (cost + fee) / shares, "top": top,
                                    "best": abs(amount - math.floor(at_best * 100) / 100) < 1e-9,
                                    "if_up": up - paid - amount, "if_down": down - paid - amount})
                options = options[:self.MANUAL_OPTIONS]
            prob = None if fair_up is None else (fair_up if side == "up" else 1 - fair_up)
            sides[side] = {"ask": asks[0][0] if asks else None, "chance": prob, "options": options}
        m = self.mirror_of(t) if mode == "sim" else None
        if m:  # (a round taken over: each option's real-money part, and whether Polymarket takes it)
            for side, x in sides.items():
                for o in x["options"]:
                    real = round(o["amount"] * m["ratio"], 2)
                    o["real"] = real
                    o["real_ok"] = real >= self.MIN_BUY_USD and o["shares"] * m["ratio"] >= least
        return {"now": now, "end": t.window + t.window_seconds, "seconds_left": seconds_left, "mirror": m,
                "open": seconds_left >= self.MANUAL_MIN_LEFT, "held": held, "paid": paid, "paid_side": paid_side,
                "locks": self._manual_locks(t, now, held, paid, cfg, ceiling, least) if not m else [],
                "now_if_up": held["up"] - paid, "now_if_down": held["down"] - paid, "sides": sides}

    def _manual_held(self, mode, t):
        """What the round holds: shares a side, all it paid, and what each side cost."""
        held, paid_side = {"up": 0.0, "down": 0.0}, {"up": 0.0, "down": 0.0}
        for side, shares, cost in self.store._x(
                "SELECT side, shares, cost + fee FROM bets WHERE mode = ? AND status = 'filled' AND asset = ?"
                " AND minutes = ? AND window_start = ?", ("live" if mode == "live" else "paper", t.asset, t.minutes, t.window)):
            held[side] += shares
            paid_side[side] += cost
        return held, sum(paid_side.values()), paid_side

    LOCK_STEPS = 40

    def _manual_locks(self, t, now, held, paid, cfg, ceiling, least):
        """The owner, 30.10.2026: what to buy now so the round makes money whoever wins (both sides positive), at the
        top of the window: of each side, the cheapest amount that locks it and the one that locks the most.
        Once the round is locked, only what makes it better: more on both sides, or more on the side leading."""
        if (held["up"] or held["down"]) and held["up"] - paid > 0 and held["down"] - paid > 0:
            return self._manual_better(t, now, held, paid, cfg, ceiling, least)
        found = []
        for side in ("up", "down"):
            asks = sorted(self._manual_asks(t, side, now))
            if not asks:
                continue
            depth = sum(size * (p + taker_fee_per_share(p, cfg.fee_rate, cfg.fee_exponent)) for p, size in asks)
            top = min(ceiling, depth)
            got = []  # (amounts spread evenly, and finely from a dollar up: a lock is often a small buy)
            fine = [self.MIN_BUY_USD * 1.05 ** k for k in range(int(math.log(max(top, 1.0)) / math.log(1.05)) + 1)]
            for amount in sorted({math.floor(a * 100) / 100 for a in [top * k / self.LOCK_STEPS for k in range(1, self.LOCK_STEPS + 1)] + fine}):
                if amount < self.MIN_BUY_USD or amount > top:
                    continue
                taken = []
                shares, cost, fee, _ = simulate_buy(asks, amount, 1.0, cfg, taken)
                if cost + fee < amount * 0.999 or shares < least or cost < self.MIN_BUY_USD or self._crumb(taken):
                    continue
                up = held["up"] + (shares if side == "up" else 0.0)
                down = held["down"] + (shares if side == "down" else 0.0)
                iu, idn = up - paid - amount, down - paid - amount
                if iu > 0 and idn > 0:
                    got.append({"side": side, "amount": amount, "shares": shares, "avg": (cost + fee) / shares,
                                "if_up": iu, "if_down": idn, "sure": min(iu, idn)})
            if got:
                cheapest, most = got[0], max(got, key=lambda x: x["sure"])
                found += [dict(cheapest, kind="cheapest")] + ([dict(most, kind="most")] if most is not cheapest else [])
        found = sorted(found, key=lambda x: -x["sure"])[:4]
        if not held["up"] and not held["down"]:  # (nothing here yet, as when joining a trade of the simulation's: a
            books = {s: sorted(self._manual_asks(t, s, now)) for s in ("up", "down")}  # pair is the only lock from zero)
            pair = self._manual_pair_offer(books, {"up": 0.0, "down": 0.0}, cfg, ceiling, least, from_zero=True)
            found = ([pair] if pair else []) + found
        return found

    @staticmethod
    def _crumb(taken):
        """A buy that ends on a crumb of a far dearer level (30.10.2026: $1 of Down was 92 shares at 1c and a cent's
        worth at 99c). The real order's price cap is its last level, so if the cheap shares are gone a moment
        later, it buys at the dear price instead. Not offered: what it buys must sit near where it starts."""
        if len(taken) < 2:
            return False
        return taken[-1][0] - taken[0][0] > 0.10 and taken[-1][1] < 0.1 * sum(n for _, n in taken)

    # The lock guard, a trial (the owner, 31.10.2026: "build the trial with the lock guard"): every second, each round
    # real money holds that isn't locked yet is looked at; the moment a buy of the other side makes it win whoever
    # wins, by at least `cents` a pair, it is bought (the cheapest such buy, up to `max_buy`), checked again at that
    # moment's book. Off until the owner switches it on. Each try is kept (locked, or missed and why): the trial's
    # answer is how many of the locks seen are really caught with real money.
    GUARD = "lockguard"
    GUARD_RETRY = 5  # seconds before a round is tried again after a miss

    def guard(self):
        g = self._json_setting("lock_guard", {})
        # (on unless the owner switched it off: the owner, 31.10.2026, "do whatever is needed"; locks made a profit)
        return {"on": bool(g.get("on", True)), "cents": float(g.get("cents", 3)), "scope": g.get("scope") or "all",
                "max_buy": float(g.get("max_buy", 10)), "since": g.get("since")}

    def set_guard(self, on=None, cents=None, scope=None, max_buy=None, confirmed=False):
        g = self.guard()
        if on and not g["on"] and not confirmed:
            raise ValueError("צריך אישור")
        if cents is not None:
            if not 1 <= float(cents) <= 20:
                raise ValueError("רווח לזוג: בין 1¢ ל-20¢")
            g["cents"] = float(cents)
        if scope is not None:
            g["scope"] = "manual" if scope == "manual" else "all"
        if max_buy is not None:
            if not 1 <= float(max_buy) <= self.cfg.live_max_stake_usd:
                raise ValueError(f"קנייה לנעילה: בין $1 ל-${self.cfg.live_max_stake_usd:g}")
            g["max_buy"] = float(max_buy)
        if on is not None:
            if on and not g["on"]:
                g["since"] = time.time()
            g["on"] = bool(on)
        self.store.set_setting("lock_guard", json.dumps(g))
        log.warning("Lock guard: %s", g)

    def guard_log(self):
        if not hasattr(self, "_guard_log"):
            self._guard_log = collections.deque(self._json_setting("lock_guard_log", []), maxlen=300)
        return self._guard_log

    def _guard_note(self, **e):
        L = self.guard_log()
        L.append(dict(e, ts=time.time()))
        self.store.set_setting("lock_guard_log", json.dumps(list(L)))

    def _guard_tick(self, now=None):
        G = self.guard()
        if not self.live.trades("crypto"):
            return
        now = now or time.time()
        self._join_tick(now)
        waits = self.__dict__.setdefault("_guard_wait", {})
        # (the guard switched off: still the automatic join's own rounds, a pair whose second leg didn't go in)
        only = ("" if G["scope"] == "all" else " AND variant IN ('manual', 'lockguard', 'autojoin')") if G["on"] else " AND variant = 'autojoin'"
        for asset, minutes, window in self.store._x(
                "SELECT DISTINCT asset, minutes, window_start FROM bets WHERE mode = 'live' AND status = 'filled'"
                f" AND pnl IS NULL AND minutes > 0{only}"):
            t = next((x for x in self.trackers if x.asset == asset and x.minutes == minutes and x.window == window), None)
            key = (asset, minutes, window)
            if not t or not t.market or now < waits.get(key, 0) or t.window + t.window_seconds - now < self.MANUAL_MIN_LEFT + 2:
                continue
            held, paid, _ = self._manual_held("live", t)
            if not (held["up"] or held["down"]):
                continue
            cfg = dataclasses.replace(t.market_cfg, min_edge=-1.0, min_ratio=0.0, max_ratio=0.0)
            least = t.market.get("min_order_size") or 0
            if held["up"] - paid > 0 and held["down"] - paid > 0:
                if G["on"]:
                    self._guard_better(t, key, now, held, paid, cfg, min(self.cfg.live_max_stake_usd, G["max_buy"]), least, G)
                continue  # (locked already: only made better)
            ok = []
            for o in self._manual_locks(t, now, held, paid, cfg, min(self.cfg.live_max_stake_usd, G["max_buy"]), least):
                if o.get("kind") == "pair":
                    continue
                pairs = min(held["up"] + (o["shares"] if o["side"] == "up" else 0), held["down"] + (o["shares"] if o["side"] == "down" else 0))
                if o["sure"] >= (G["cents"] if G["on"] else self.JOIN_FINISH_CENTS) / 100 * pairs:
                    ok.append(o)
            if not ok:
                continue
            o = min(ok, key=lambda x: x["amount"])
            seen = {"asset": asset, "minutes": minutes, "window": window, "side": o["side"], "amount": o["amount"],
                    "sure": o["sure"], "if_up": o["if_up"], "if_down": o["if_down"]}
            try:
                done = self.manual_add("live", asset, minutes, window, o["side"], o["amount"], lock=True, variant=self.GUARD)
                self._guard_note(status="locked", paid=done["paid"], shares=done["shares"], **seen)
                log.warning("LOCK GUARD %s-%sM %s: locked, $%.2f", asset.upper(), minutes, o["side"].upper(), done["paid"])
            except ValueError as e:
                waits[key] = now + self.GUARD_RETRY
                self._guard_note(status="missed", reason=str(e)[:200], **seen)

    # A locked round made better (the owner, 31.10.2026): a pair for under $1 raises both sides (by the guard's cents
    # a pair at least); and a side our model all but sees winning, still offered under that chance, gets more (once
    # a round, while the other side keeps two thirds of its lock, or a third when the model is surer still).
    GUARD_LEAD_PROB = 0.85
    GUARD_LEAD_SURE = 0.93
    GUARD_LEAD_EDGE = 0.02  # the chance over the price (fee in), at least

    GUARD_BETTER_MAX = 3  # improvements a round, at most (each is bought only while it betters the lock)

    def _guard_better(self, t, key, now, held, paid, cfg, ceiling, least, G):
        waits = self.__dict__.setdefault("_guard_wait", {})
        done = self.__dict__.setdefault("_guard_led", set())
        count = self.__dict__.setdefault("_guard_better_n", {})
        if count.get(key, 0) >= self.GUARD_BETTER_MAX:
            return
        base = {"kind": "improve", "asset": t.asset, "minutes": t.minutes, "window": t.window}
        for o in self._manual_better(t, now, held, paid, cfg, ceiling, least):
            if o["kind"] == "pair" and o["gain"] >= G["cents"] / 100 * o["shares"]:
                count[key] = count.get(key, 0) + 1
                seen = dict(base, side="both", amount=o["amount"], sure=o["gain"], if_up=o["if_up"], if_down=o["if_down"])
                try:
                    r = self.manual_pair("live", t.asset, t.minutes, t.window, o["up_amount"], o["down_amount"], o["first"],
                                         variant=self.GUARD)
                    self._guard_note(status="locked" if r["status"] == "filled" else "half", paid=r["paid"], reason=r.get("error"), **seen)
                except ValueError as e:
                    waits[key] = now + self.GUARD_RETRY
                    self._guard_note(status="missed", reason=str(e)[:200], **seen)
                return
        fair_up = t.snapshot.get("fair_up")
        if fair_up is None or key in done:
            return
        leads = [o for o in self._manual_better(t, now, held, paid, cfg, ceiling, least) if o["kind"] == "lead"]
        if not leads:
            return
        side = leads[0]["side"]
        chance = fair_up if side == "up" else 1 - fair_up
        if chance < self.GUARD_LEAD_PROB:
            return
        o = leads[-1] if chance >= self.GUARD_LEAD_SURE else leads[0]
        if chance < o["avg"] + self.GUARD_LEAD_EDGE:
            return  # (not cheaper than its chance: no better)
        done.add(key)
        count[key] = count.get(key, 0) + 1
        seen = dict(base, side=side, amount=o["amount"], sure=min(o["if_up"], o["if_down"]), if_up=o["if_up"], if_down=o["if_down"])
        try:
            r = self.manual_add("live", t.asset, t.minutes, t.window, side, o["amount"], lock=True, variant=self.GUARD)
            self._guard_note(status="locked", paid=r["paid"], shares=r["shares"], chance=chance, **seen)
        except ValueError as e:
            self._guard_note(status="missed", reason=str(e)[:200], **seen)

    def guard_view(self):
        G, L = self.guard(), list(self.guard_log())
        mine = [e for e in L if e.get("kind") != "join"]
        got = [e for e in mine if e["status"] == "locked"]
        J = [e for e in L if e.get("kind") == "join"]
        joined = [e for e in J if e["status"] == "locked"]
        return dict(G, tries=len(mine), locked=len(got), missed=len(mine) - len(got),
                    sure=sum(e.get("sure") or 0 for e in got), paid=sum(e.get("paid") or 0 for e in got), last=L[-12:][::-1],
                    join={"tries": len(J), "locked": len(joined), "half": sum(1 for e in J if e["status"] == "half"),
                          "missed": sum(1 for e in J if e["status"] == "missed"), "sure": sum(e.get("sure") or 0 for e in joined),
                          "max": self.JOIN_MAX, "cents": self.JOIN_CENTS * 100})

    # The automatic join (the owner, 31.10.2026: "always, no switches: listen to every trade the simulation or the lab
    # opens, and when you see a chance to make me a lock, make it"). With real money on (by itself or with the owner's
    # approval): each running round the simulation or the lab is in, where real money holds nothing yet, is watched
    # every second; the moment both sides together cost under $1 by at least JOIN_CENTS a pair (fees in), a pair is
    # bought (up to JOIN_MAX a side), the thinner book first. If the second leg doesn't go in, the guard above keeps
    # trying to lock the one left. Nothing else: no plain bet on one side is ever bought here.
    JOIN = "autojoin"
    JOIN_CENTS = 0.02  # a pair's profit, at least (2c a pair: a few percent)
    JOIN_MAX = 10.0  # dollars a side
    JOIN_FINISH_CENTS = 1  # a half pair locked at any profit (it's a naked bet until then)

    def _join_tick(self, now):
        waits = self.__dict__.setdefault("_join_wait", {})
        rounds = {(a, m, w) for a, m, w in self.store._x(
            "SELECT DISTINCT asset, minutes, window_start FROM bets WHERE mode IN ('paper', 'lab') AND status = 'filled'"
            " AND pnl IS NULL AND minutes > 0 AND window_start >= ?", (now - 3600,))}
        for t in self.trackers:
            key = (t.asset, t.minutes, t.window)
            if key not in rounds or not t.market or now < waits.get(key, 0) or t.window + t.window_seconds - now < 15:
                continue
            held, _, _ = self._manual_held("live", t)
            if held["up"] or held["down"]:
                continue  # (real money is in this round already: the guard's)
            cfg = dataclasses.replace(t.market_cfg, min_edge=-1.0, min_ratio=0.0, max_ratio=0.0)
            books = {s: sorted(self._manual_asks(t, s, now)) for s in ("up", "down")}
            o = self._manual_pair_offer(books, {"up": 0.0, "down": 0.0}, cfg, min(self.JOIN_MAX, self.cfg.live_max_stake_usd),
                                        t.market.get("min_order_size") or 0, from_zero=True)
            if not o or o["gain"] < self.JOIN_CENTS * o["shares"]:
                continue
            seen = {"kind": "join", "asset": t.asset, "minutes": t.minutes, "window": t.window, "side": "both",
                    "amount": o["amount"], "sure": o["gain"], "if_up": o["if_up"], "if_down": o["if_down"]}
            waits[key] = now + 5
            try:
                done = self.manual_pair("live", t.asset, t.minutes, t.window, o["up_amount"], o["down_amount"], o["first"],
                                        safe=False, variant=self.JOIN)
                self._guard_note(status="locked" if done["status"] == "filled" else "half", paid=done["paid"],
                                 reason=done.get("error"), **seen)
                log.warning("AUTO JOIN %s: pair %s, $%.2f", t.key.upper(), done["status"], done["paid"])
            except ValueError as e:
                self._guard_note(status="missed", reason=str(e)[:200], **seen)

    LEAD_KEEPS = (2 / 3, 1 / 3)  # what the other side keeps of its lock, after a buy on the leading side

    def _manual_better(self, t, now, held, paid, cfg, ceiling, least):
        """The owner, 30.10.2026: a locked round, and a buy that betters it while both sides still win. A pair (a
        share of each side for less than the dollar it pays) raises both sides alike; a buy on the side leading
        (the model's, else the dearer) raises that side, for part of what the other side locks."""
        books = {s: sorted(self._manual_asks(t, s, now)) for s in ("up", "down")}
        now_if = {s: held[s] - paid for s in ("up", "down")}
        fair_up = t.snapshot.get("fair_up")
        if fair_up is not None:
            lead = "up" if fair_up >= 0.5 else "down"
        else:
            lead = max(("up", "down"), key=lambda s: books[s][0][0] if books[s] else 0.0)
        other = "down" if lead == "up" else "up"
        found = []
        for keep in self.LEAD_KEEPS if books[lead] else ():
            amount = math.floor(now_if[other] * (1 - keep) * 100) / 100
            if amount < self.MIN_BUY_USD or amount > ceiling:
                continue
            taken = []
            shares, cost, fee, _ = simulate_buy(books[lead], amount, 1.0, cfg, taken)
            if cost + fee < amount * 0.999 or shares < least or cost < self.MIN_BUY_USD or self._crumb(taken):
                continue
            after = {s: now_if[s] - amount + (shares if s == lead else 0.0) for s in ("up", "down")}
            if after[lead] > now_if[lead] and after[other] > 0:
                found.append({"kind": "lead", "side": lead, "amount": amount, "shares": shares, "avg": (cost + fee) / shares,
                              "if_up": after["up"], "if_down": after["down"], "sure": min(after.values())})
        pair = self._manual_pair_offer(books, now_if, cfg, ceiling, least)
        return ([pair] if pair else []) + found

    def _manual_pair_offer(self, books, now_if, cfg, ceiling, least, from_zero=False):
        """The most a pair adds now: n shares of each side, for less than the n dollars they pay whoever wins.
        The leg bought first keeps the round locked by itself, so a second leg the book refuses leaves it winning.
        From zero (from_zero) no leg locks alone: the thinner book goes first, and if the second leg doesn't go in,
        one side is left (the window says so before the click)."""
        if not books["up"] or not books["down"]:
            return None

        def cost(asks, n):  # (what n shares cost from the cheapest up, with the fee; None past the book, or when
            left, paid, bare, taken = n, 0.0, 0.0, []  # the shares alone cost under the dollar Polymarket takes)
            for price, size in asks:
                take = min(size, left)
                taken.append((price, take))
                paid += take * (price + taker_fee_per_share(price, cfg.fee_rate, cfg.fee_exponent))
                bare += take * price
                left -= take
                if left <= 1e-9:
                    return paid if bare >= self.MIN_BUY_USD and not self._crumb(taken) else None
            return None
        depth = min(sum(size for _, size in books["up"]), sum(size for _, size in books["down"]))
        best, n = None, max(least, 1.0)
        while n <= depth + 1e-9:
            cu, cd = cost(books["up"], n), cost(books["down"], n)
            if cu is not None and cd is not None and cu + cd < n and max(cu, cd) <= ceiling \
                    and (from_zero or now_if["down"] - cu > 0 or now_if["up"] - cd > 0):
                gain = n - cu - cd
                if not best or gain > best["gain"]:
                    best = {"kind": "pair", "side": "both", "shares": n, "gain": gain, "amount": cu + cd,
                            "first": ("up" if sum(z for _, z in books["up"]) <= sum(z for _, z in books["down"]) else "down")
                            if from_zero else "up" if now_if["down"] - cu > 0 else "down", "safe": not from_zero,
                            "up_amount": math.floor(cu * 100) / 100, "down_amount": math.floor(cd * 100) / 100,
                            "avg": (cu + cd) / n, "if_up": now_if["up"] + gain, "if_down": now_if["down"] + gain,
                            "sure": min(now_if.values()) + gain}
            n = depth if n < depth < n * 1.1 else n * 1.1  # (a tenth more each step, and the whole book last)
        return best

    def manual_pair(self, mode, asset, minutes, window_start, up_amount, down_amount, first="up", safe=True, variant=None):
        """A pair in one click: first the leg that keeps the round locked alone, then the other, each bought only
        while the round stays locked. If the second doesn't go in, the first stays and the owner is told."""
        amounts = {"up": up_amount, "down": down_amount}
        first = "down" if first == "down" else "up"
        second = "down" if first == "up" else "up"
        if not safe:  # (from zero only: a round that holds something keeps the guard on both legs)
            held, _, _ = self._manual_held(mode, self._manual_round(asset, minutes, window_start)[0])
            safe = bool(held["up"] or held["down"])
        got = {first: self.manual_add(mode, asset, minutes, window_start, first, amounts[first], lock=safe, variant=variant),
               second: None}
        try:
            got[second] = self.manual_add(mode, asset, minutes, window_start, second, amounts[second], lock=True, variant=variant)
        except ValueError as e:
            return dict(got, status="half", first=first, error=str(e), paid=got[first]["paid"])
        return dict(got, status="filled", first=first, paid=got["up"]["paid"] + got["down"]["paid"])

    def manual_add(self, mode, asset, minutes, window_start, side, amount, lock=False, variant=None):
        """Buy `amount` dollars of `side` in this round now, at what the book offers (the whole
        amount or nothing, as a real order), whatever a rule's edge says: the owner decided. The
        owner's protections still hold (the simulation's limits, real money's caps and the day's
        loss limit)."""
        if mode not in ("sim", "live") or side not in ("up", "down"):
            raise ValueError("bad request")
        amount = float(amount)
        if not 0 < amount <= 10000:
            raise ValueError("סכום לא תקין")
        t, now, seconds_left = self._manual_round(asset, minutes, window_start)
        if seconds_left < self.MANUAL_MIN_LEFT:
            raise ValueError(f"נשארו פחות מ-{self.MANUAL_MIN_LEFT} שניות לסבב")
        asks = self._manual_asks(t, side, now)
        if not asks:
            raise ValueError("אין מוכרים בצד הזה עכשיו")
        fair_up, raw_up = t.snapshot.get("fair_up"), t.snapshot.get("fair_raw")
        if fair_up is None:
            raise ValueError("המודל עוד לא חישב סיכוי לסבב הזה")
        prob = fair_up if side == "up" else 1 - fair_up
        cfg = dataclasses.replace(t.market_cfg, min_edge=-1.0, min_ratio=0.0, max_ratio=0.0, stake_usd=amount)
        taken = []
        shares, cost, fee, top = simulate_buy(asks, amount, prob, cfg, taken)
        if shares <= 0 or cost + fee < amount * 0.999:
            raise ValueError(f"בספר יש עכשיו רק ${cost + fee:.2f} בצד הזה, פחות מהסכום")
        if self._crumb(taken):
            raise ValueError(f"בסכום הזה הקנייה גולשת לפירור במחיר {taken[-1][0] * 100:.0f}¢ (הכל השאר ב-{taken[0][0] * 100:.0f}¢):"
                             " ההגנה על המחיר הייתה נקבעת שם. לא נקנה כלום; בחר סכום אחר")
        if cost < self.MIN_BUY_USD:  # (Polymarket's dollar is the shares' price alone; the same in the simulation)
            raise ValueError(f"המניות עולות ${cost:.2f} בלי העמלה, ופולימרקט מקבל קנייה רק מ-$1. בחר סכום גדול קצת יותר")
        fill = Fill(side=side, fair_prob=prob, best_ask=min(p for p, _ in asks), avg_price=cost / shares, shares=shares,
                    cost=cost, fee=fee, edge=prob - (cost + fee) / shares, limit_price=top)
        if lock:  # (a lock bought in one click: only if it still locks now, at the book as it is)
            held, paid, _ = self._manual_held(mode, t)
            up = held["up"] + (shares if side == "up" else 0.0)
            down = held["down"] + (shares if side == "down" else 0.0)
            if not (up - paid - amount > 0 and down - paid - amount > 0):
                raise ValueError("המחיר זז: עכשיו זה כבר לא נועל רווח בשני הצדדים. לא נקנה כלום")
        if mode == "sim":
            m = self.mirror_of(t)
            if not m and t.can_open and not t.can_open("crypto", fill.total_paid, side, t.window):
                raise ValueError("ההגבלות של הסימולציה לא מאפשרות עוד טרייד עכשיו (טריידים פתוחים / אותו כיוון / הפסד יומי)")
            if m:  # (a round taken over: real money first, at the same moment; if it can't, neither)
                if not self.live.approval() or not self.live.trades("crypto"):
                    raise ValueError("הטרייד בשליטה שלך, והמסחר בכסף אמיתי לא פתוח: שום דבר לא נקנה")
                self._mirror_buy(t, m, side, amount, now, seconds_left)
            self.store.add_bet(now, t.asset, t.minutes, t.window, seconds_left, fill, variant=variant or self.MANUAL, stake=amount,
                               fair_raw=None if raw_up is None else (raw_up if side == "up" else 1 - raw_up))
            status = "filled"
        else:
            if not self.live.trades("crypto"):
                raise ValueError("המסחר בכסף אמיתי כבוי")
            # (in the approval mode the owner's own click, or the guard they switched on, is the approval)
            status = self.live.maybe_trade(now, t.asset, t.minutes, t.window, seconds_left, fill, t.market, t.market_cfg,
                                           "crypto", None, variant or self.MANUAL, amount, round_stake=amount,
                                           approved=variant in (self.GUARD, self.JOIN) or self.live.approval())
            if status is None:
                last = self.live.skips[-1] if self.live.skips else None
                raise ValueError(last["reason"] if last and last["ts"] >= now else "ההזמנה לא נשלחה")
            if status != "filled":
                raise ValueError("פולימרקט דחתה את ההזמנה: " + reject_reason(self.live.last_error))
        log.warning("MANUAL %s %s %s %s: $%.2f at %.1fc", mode.upper(), t.key.upper(), side.upper(), status,
                    amount, fill.avg_price * 100)
        return {"status": status, "shares": fill.shares, "avg_price": fill.avg_price, "paid": fill.total_paid}

    def _apply_main(self, main):
        rules = self._rules_by_market(main, "sim")
        for t in self.trackers:
            mine = rules.get((t.asset, t.minutes), [])
            t.set_main_rules(mine, 1.0 if mine else self.cfg.lab_record_seconds)
        self.main_trackers = [t for t in self.trackers if t.main]

    # Real money has its own strategy: it starts as the simulation's and changes only when the
    # owner pushes to it (or switched on the automatic push for real money).
    def live_main(self):
        stored = self._list_setting("live_main")
        return self.main_strategies() if stored is None else stored

    def strategies_for(self, mode):
        return self.live_main() if mode == "live" else self.main_strategies()

    def _apply_live_main(self, main):
        rules = self._rules_by_market(main, "live")
        on = [x for x in proof.SPECS.values() if hasattr(self, "store") and self.proof_state(x.key).get("state") == "running"]
        for t in self.trackers:
            t.live_rules = rules.get((t.asset, t.minutes), [])
            t.proof, t.proofs = None, {}
            for x in on:
                if (t.asset, t.minutes) == (x.asset, x.minutes):  # (a proof test's rule, beside them)
                    v = lab.Variant.from_key(x.variant)
                    t.live_rules = [r for r in t.live_rules if r.key != v.key] + [v]
                    t.proofs[v.key] = {"key": v.key, "shares": x.shares, "stake": x.stake,
                                       "ok": (lambda which=x.key: self._proof_ok(which))}
                    if x.key == "a":
                        t.proof = t.proofs[v.key]

    # ---------- the proof tests (proof.py): a frozen rule with real money at a small size, judged on real fills ----------
    def proof_state(self, which="a"):
        return proof.load(self.store.get_setting(proof.spec_of(which).setting), {"state": "ready"})

    def _proof_set(self, state, which="a"):
        self.store.set_setting(proof.spec_of(which).setting, json.dumps(state))
        self.__dict__.pop("_proof_ok_cache", None)
        self._apply_live_main(self.live_main())

    def _proof_numbers(self, state, marks=False, which="a"):
        x = proof.spec_of(which)
        db = connect(self.cfg.db_path)
        try:
            kept = None
            if marks:
                kept = proof.load(self.store.get_setting(x.marks), {})
                if proof.marks(db, proof.rows(db, state.get("since"), x), kept, x):
                    self.store.set_setting(x.marks, json.dumps(kept))
            return proof.numbers(db, state, period_starts(time.time(), self.cfg.timezone)["day"], self.cfg.fee_rate, kept, x)
        finally:
            db.close()

    def _proof_ok(self, which="a"):
        """Before each new bet of a test: its verdict (reached: the test ends itself), the day's fills and the day's
        stop. Why not now, or None."""
        now = time.time()
        cache = self.__dict__.setdefault("_proof_ok_cache", {})
        hit = cache.get(which)
        if hit and now - hit[0] < 5:
            return hit[1]
        P = self.proof_state(which)
        why = None
        if P.get("state") != "running":
            why = f"{proof.spec_of(which).name} לא פועל"
        else:
            n = self._proof_numbers(P, which=which)
            if n["verdict"]:
                self._proof_end(P, n, which)
                why = f"{proof.spec_of(which).name} הסתיים"
            else:
                why = proof.day_block(n)
        self.__dict__.setdefault("_proof_ok_cache", {})[which] = (now, why)
        return why

    def _proof_end(self, P, n, which="a"):
        P.update(state=n["verdict"], ended=time.time(), final={k: n[k] for k in ("settled", "wins", "pnl", "paid", "roi")})
        log.warning("PROOF TEST %s over: %s (%d fills, %+.2f$ on %.2f$)", which.upper(), n["verdict"], n["settled"], n["pnl"], n["paid"])
        self._proof_set(P, which)

    def proof_start(self, confirm=False, pause_others=False, fresh=False, which="a"):
        """The owner starts a test (or goes on with one he stopped; fresh: a new one from zero). Real money: by his
        confirmation only. pause_others (the first test's): real money's other strategies paused while it runs (kept,
        to bring back); the second test runs beside them, that is what it is for."""
        x = proof.spec_of(which)
        if not confirm:
            raise ValueError("מבחן בכסף אמיתי צריך את האישור שלך")
        if not any((t.asset, t.minutes) == (x.asset, x.minutes) for t in self.trackers):
            raise ValueError("הבוט לא עוקב אחרי ביטקוין 5 דקות")
        P = self.proof_state(which)
        now = time.time()
        if fresh or P.get("state") in ("ready", "failed", "passed", "unproven") or not P.get("since"):
            P = {"state": "running", "since": now, "started": now, "paused_others": P.get("paused_others") or []}
            self.store.set_setting(x.marks, "{}")
        else:
            P.update(state="running", resumed=now)
        if pause_others and which == "a":
            main = self.live_main()
            hit = [m for m in main if not m.get("paused")]
            for m in hit:
                m["paused"] = True
            if hit:
                P["paused_others"] = P.get("paused_others", []) + [[m["asset"], m["minutes"], m["variant"]] for m in hit]
                self._save_version(main, "מבחן ההוכחה: שאר האסטרטגיות בכסף אמיתי הושהו", "pause", mode="live")
                self._save_for("live", main, reset_readiness=False)
        # (the first test's rule in the lab, beside it: the simulation's fills against the real ones)
        B = self.lab_bridge()
        if which == "a" and "proof|s1" not in B:
            B["proof|s1"] = {"track": "proof", "code": "s1", "since": now, "keys": [[x.asset, x.minutes, x.variant]]}
            self.store.set_setting("lab_bridge", json.dumps(B))
            self.__dict__.pop("_hub_cache", None)
            if getattr(self, "current_variants", None) is not None:
                self._refresh_lab_variants()
        self._proof_set(P, which)
        log.warning("PROOF TEST %s started (%s %sm %s, %s a bet)", which.upper(), x.asset, x.minutes, x.variant,
                    f"{x.shares:g} shares" if x.shares else f"${x.stake:g}")
        return self.proof_view(which)

    def proof_stop(self, which="a"):
        """The owner stops it (its fills kept: he can go on later)."""
        x = proof.spec_of(which)
        P = self.proof_state(which)
        if P.get("state") == "running":
            P.update(state="paused", stopped=time.time())
            self._proof_set(P, which)
            for t in self.trackers:  # (its resting bid, if one is out, cancelled now)
                if (t.asset, t.minutes) == (x.asset, x.minutes) and x.variant in t.live_maker_have:
                    t._live_maker_drop(x.variant, time.time())
        return self.proof_view(which)

    def proof_others_back(self):
        """Real money's strategies the test paused: running again."""
        P = self.proof_state()
        keys = {tuple(k) for k in P.get("paused_others") or []}
        main = self.live_main()
        hit = [m for m in main if (m["asset"], m["minutes"], m["variant"]) in keys and m.get("paused")]
        for m in hit:
            m["paused"] = False
        if hit:
            self._save_version(main, "מבחן ההוכחה: האסטרטגיות שהושהו חזרו לפעול", "resume", mode="live")
            self._save_for("live", main, reset_readiness=False)
        P["paused_others"] = []
        self.store.set_setting("proof_test", json.dumps(P))
        return self.proof_view()

    def proof_view(self, which="a"):
        x = proof.spec_of(which)
        P = self.proof_state(which)
        n = self._proof_numbers(P, marks=True, which=which) if P.get("since") else None
        if n and P.get("state") == "running" and n["verdict"]:
            self._proof_end(P, n, which)
            P = self.proof_state(which)
        t = next((t for t in self.trackers if (t.asset, t.minutes) == (x.asset, x.minutes)), None)
        want = t.live_maker_want.get(x.variant) if t else None
        have = t.live_maker_have.get(x.variant) if t else None
        live = self.live
        why = None
        if P.get("state") == "running":
            why = ("המסחר בכסף אמיתי כבוי: המבחן יתחיל לסחור כשתדליק אותו" if not live or not live.trades("crypto")
                   else "כסף אמיתי במצב אישור ידני: המבחן לא נכנס לבד" if live.approval() else n and proof.day_block(n))
        b = next((b for b in (getattr(self, "lab", None) or {}).get("board") or []
                  if (b["asset"], b["minutes"], b["variant"]) == (x.asset, x.minutes, x.variant)), None)
        others = [m for m in self.live_main() if not m.get("paused")]
        v = lab.Variant.from_key(x.variant)
        return {"which": which, "name": x.name, "state": P.get("state"), "since": P.get("since"), "ended": P.get("ended"), "numbers": n, "why": why,
                "rule": {"asset": x.asset, "minutes": x.minutes, "variant": x.variant, "shares": x.shares, "stake": x.stake,
                         "edge": v.min_edge, "chance": v.min_chance, "from": v.max_seconds_left, "to": v.min_seconds_left,
                         "day_fills": x.day_fills, "day_stop": x.day_stop, "rests": Tracker.STAND_FOR,
                         "stages": [list(s) for s in x.stages]},
                "resting": (have or want) and {"side": (have or want)["side"], "price": (have or want)["price"],
                                               "placed": bool(have and have.get("order_id"))},
                "skips": [k for k in list(live.skips)[-40:] if (k["asset"], k["minutes"]) == (x.asset, x.minutes)][-5:][::-1] if live else [],
                "lab": b and {k: b.get(k) for k in ("bets", "wins", "roi", "roi_pessimistic", "status")},
                # (the first test asks whether to pause the others; the second runs beside them by design)
                "others": len(others) if which == "a" else 0, "mirror": bool(self.lab_mirror().get("on")) if which == "a" else False,
                "paused_others": len(P.get("paused_others") or []) if which == "a" else 0,
                "marks_warn": proof.MARK_WARN, "marks_least": proof.MARK_LEAST}

    def _save_live_main(self, main, reset_readiness=True):
        self.store.set_setting("live_main", json.dumps(main))
        # Readiness for real money is judged afresh on the new strategy's own bets.
        if reset_readiness:
            self.store.set_setting("live_changed_at", str(time.time()))
        self._apply_live_main(main)
        log.warning("Real-money strategy is now: %s", ", ".join(f"{m['asset']}-{m['minutes']}m {m['variant']}" for m in main))
        self._refresh_lab_soon()

    def _refresh_lab_soon(self):
        """The lab's table and readiness after the owner changed strategies. On the running server
        in the background (a pass over every trade takes a second or two there), so the click
        answers at once; several changes in a row make one pass."""
        if not self.streaming:
            self.refresh_lab()
            return
        if not self._lab_queued.acquire(blocking=False):
            return  # one is already waiting and will see this change too

        def run():
            with self._learn_lock:
                self._lab_queued.release()
                try:
                    self.refresh_lab()
                except Exception as e:
                    log.warning("refresh_lab: %s", e)
        threading.Thread(target=run, daemon=True, name="lab-refresh").start()

    def _save_for(self, mode, main, reset_readiness=True):
        (self._save_live_main if mode == "live" else self._save_main)(main, reset_readiness)
        if getattr(self, "current_variants", None) is not None:
            self._refresh_lab_variants()  # the lab runs whatever the owner connects
        self._apply_money()  # the day's limit follows how much is connected

    def promote(self, asset, minutes, variant, mode="sim"):
        """Make a proven lab rule the strategy on its market (the owner's decision)."""
        self.push([(asset, minutes, variant)], mode=mode)

    def _weakest(self, main, asset, minutes, board, keep=None):
        """Of the rules running on a market, the one the lab rates lowest (pessimistic return)."""
        on = [m for m in main if (m["asset"], m["minutes"]) == (asset, minutes) and m["variant"] != keep]
        score = lambda m: (board.get((asset, minutes, m["variant"])) or {}).get("roi_pessimistic")
        return min(on, key=lambda m: -9 if score(m) is None else score(m), default=None)

    def push(self, changes, label_prefix="", mode="sim", replace=False, allow_unproven=False):
        """Add strategies to the simulation or to real money: each change puts a lab rule on its
        market, next to what runs there (replace: instead of it). A market runs at most
        max_rules_per_market; past that the weakest one makes room. Real money takes only proven
        rules; the simulation can take any, when the owner asks for it explicitly. Saved as a new
        version, so the one before it can always be restored."""
        board = {(b["asset"], b["minutes"], b["variant"]): b for b in (self.lab or {}).get("board", [])}
        if not changes:
            raise ValueError("אין שינוי לדחוף")
        main = self.strategies_for(mode)
        texts, stats = [], []
        for asset, minutes, variant in changes:
            _lab_only(variant, mode)
            row = board.get((asset, minutes, variant))
            if row is None or (row["status"] != "proven" and not (allow_unproven and mode == "sim")):
                raise ValueError("לכסף אמיתי אפשר לדחוף רק אסטרטגיה מוכחת" if mode == "live" else "אפשר לדחוף רק אסטרטגיה מוכחת")
            if not any((t.asset, t.minutes) == (asset, minutes) for t in self.trackers):
                raise ValueError("השוק הזה לא במעקב")
            if any((m["asset"], m["minutes"], m["variant"]) == (asset, minutes, variant) for m in main):
                continue  # already running there
            if replace:
                main = [m for m in main if (m["asset"], m["minutes"]) != (asset, minutes)]
            elif sum(1 for m in main if (m["asset"], m["minutes"]) == (asset, minutes)) >= self.max_rules():
                weakest = self._weakest(main, asset, minutes, board)
                main = [m for m in main if m is not weakest]
                texts.append(f"הוצאה (הכי חלשה בשוק): {asset.upper()} {minutes}m: {lab.describe(weakest['variant'])}")
            main.append({"asset": asset, "minutes": minutes, "variant": variant, "since": time.time()})
            self._set_removed(mode, (asset, minutes, variant), False)
            self._set_deleted((asset, minutes, variant), False)
            texts.append(f"{asset.upper()} {minutes}m: {lab.describe(variant)}")
            stats.append({k: row.get(k) for k in ("asset", "minutes", "variant", "bets", "roi", "roi_pessimistic",
                                                   "oos_bets", "oos_roi", "oos_pessimistic")})
        if not stats:
            raise ValueError("האסטרטגיה כבר רצה שם")
        self._save_version(main, label_prefix + "; ".join(texts), "push", stats, mode=mode)
        self._save_for(mode, main)

    def remove_strategy(self, asset, minutes, variant, mode="sim"):
        """Take one rule off the simulation or real money (the owner's decision, the original
        ones and the last one included). It stays in that mode's "taken out" list, to put back
        or delete. Already out: nothing to do (a second click, or a page a moment behind)."""
        main = self.strategies_for(mode)
        key = (asset, minutes, variant)
        left = [m for m in main if (m["asset"], m["minutes"], m["variant"]) != key]
        if len(left) == len(main):
            return
        self._set_removed(mode, key, True)
        self._save_version(left, f"הוסרה: {asset.upper()} {minutes}m: {lab.describe(variant)}", "remove", mode=mode)
        self._save_for(mode, left)

    # Taken-out strategies, per mode, so they can be put back; and the ones deleted for good,
    # which no list shows any more (until they are added from the lab again).
    def removed_strategies(self):
        s = self._json_setting("removed_strategies", {})
        return {m: [k for k in s.get(m, []) if isinstance(k, list) and len(k) == 3] for m in ("sim", "live")}

    def _set_removed(self, mode, key, on):
        s = self.removed_strategies()
        key = [key[0], int(key[1]), key[2]]
        s[mode] = [k for k in s[mode] if k != key] + ([key] if on else [])
        self.store.set_setting("removed_strategies", json.dumps(s))
        self.hide_removed(mode, key, False)  # a fresh removal shows in the trading tab again

    # Taken-out strategies the owner closed (✕) in a trading tab: still taken out (the settings list
    # them), just no longer shown there.
    def hidden_removed(self):
        s = self._json_setting("removed_hidden", {})
        return {m: [k for k in s.get(m, []) if isinstance(k, list) and len(k) == 3] for m in ("sim", "live")}

    def hide_removed(self, mode, key, on=True):
        s = self.hidden_removed()
        key = [key[0], int(key[1]), key[2]]
        s[mode] = [k for k in s[mode] if k != key] + ([key] if on else [])
        self.store.set_setting("removed_hidden", json.dumps(s))

    def deleted_strategies(self):
        return set(self._json_setting("deleted_strategies", []))

    def _set_deleted(self, key, on):
        deleted = self.deleted_strategies()
        (deleted.add if on else deleted.discard)(_key(*key))
        self.store.set_setting("deleted_strategies", json.dumps(sorted(deleted)))

    def undelete_strategy(self, asset, minutes, variant):
        """Bring a deleted strategy back into the lists (not connected anywhere)."""
        self._set_deleted((asset, int(minutes), variant), False)

    def max_rules(self):
        """At most this many strategies on one market, in each mode (the owner's number, or 3)."""
        return int(self.store.get_setting("max_rules_per_market") or self.cfg.max_rules_per_market)

    def set_max_rules(self, n):
        n = int(n)
        if not 1 <= n <= 20:
            raise ValueError("מקסימום אסטרטגיות בשוק: בין 1 ל-20")
        self.store.set_setting("max_rules_per_market", str(n))
        log.warning("At most %d strategies a market", n)

    def put_back_strategy(self, asset, minutes, variant, mode="sim"):
        """Put a strategy back into the simulation or real money: one taken out earlier, an
        original one, or one running in the other mode. The owner's call, proven or not."""
        key = (asset, int(minutes), variant)
        main = self.strategies_for(mode)
        if any((m["asset"], m["minutes"], m["variant"]) == key for m in main):
            return
        if not any((t.asset, t.minutes) == key[:2] for t in self.trackers):
            raise ValueError("השוק הזה לא במעקב")
        if sum(1 for m in main if (m["asset"], m["minutes"]) == key[:2]) >= self.max_rules():
            raise ValueError(f"כבר רצות {self.max_rules()} אסטרטגיות בשוק הזה. צריך להוציא אחת קודם.")
        lab.Variant.from_key(variant)  # a rule the system knows
        _lab_only(variant, mode)
        main.append({"asset": key[0], "minutes": key[1], "variant": variant, "since": time.time()})
        self._set_removed(mode, key, False)
        self._set_deleted(key, False)
        self._save_version(main, f"הוחזרה: {asset.upper()} {minutes}m: {lab.describe(variant)}", "putback", mode=mode)
        self._save_for(mode, main)

    def delete_strategy(self, asset, minutes, variant):
        """Delete a strategy for good: out of the simulation and real money, and off every list."""
        key = (asset, int(minutes), variant)
        for mode in ("sim", "live"):
            main = self.strategies_for(mode)
            left = [m for m in main if (m["asset"], m["minutes"], m["variant"]) != key]
            if len(left) != len(main):
                self._save_version(left, f"נמחקה: {asset.upper()} {minutes}m: {lab.describe(variant)}", "delete", mode=mode)
                self._save_for(mode, left)
            self._set_removed(mode, key, False)
        self._set_deleted(key, True)

    # When a lab strategy becomes proven: a mail, and for each of the simulation and real money
    # whose automatic push the owner switched on, a push (only if it beats what runs there).
    def auto_push(self, mode="sim"):
        return self.store.get_setting("live_auto_push" if mode == "live" else "lab_auto_push", "0") == "1"

    def set_auto_push(self, on, mode="sim"):
        self.store.set_setting("live_auto_push" if mode == "live" else "lab_auto_push", "1" if on else "0")
        log.warning("Automatic push of proven strategies (%s): %s", mode, "on" if on else "off")

    # A strategy that reaches stage 3 of 4 (a candidate: profitable even in the pessimistic case, now
    # tested on new data) goes into the simulation at once, when the owner has this on (the default),
    # and an email says so. Per market only the best new one, and only if it beats the weakest of
    # the market's strategies when the market is full (that one makes room). The lab-only kinds
    # (both sides) never go. Saved as a version, so the one before it can always be restored.
    def auto_candidates(self):
        # (off by default: a candidate is the luckiest of hundreds, not yet tested on new data)
        return self.store.get_setting("lab_auto_candidates", "0") == "1"

    def set_auto_candidates(self, on):
        self.store.set_setting("lab_auto_candidates", "1" if on else "0")
        log.warning("Candidates into the simulation automatically: %s", "on" if on else "off")

    def _on_candidates(self, fresh):
        if not fresh or not self.auto_candidates() or getattr(self, "notifier", None) is None:
            return
        board = {(b["asset"], b["minutes"], b["variant"]): b for b in (self.lab or {}).get("board", [])}
        running = self.strategies_for("sim")
        on = {(m["asset"], m["minutes"], m["variant"]) for m in running}
        tracked = {(t.asset, t.minutes) for t in self.trackers}
        best = {}
        for b in fresh:
            key = (b["asset"], b["minutes"])
            if b.get("family") == "pair" or (*key, b["variant"]) in on or key not in tracked:
                continue
            if key not in best or (b["roi_pessimistic"] or -9) > (best[key]["roi_pessimistic"] or -9):
                best[key] = b
        added = []
        for (asset, minutes), b in best.items():
            weakest = None
            if sum(1 for m in running if (m["asset"], m["minutes"]) == (asset, minutes)) >= self.max_rules():
                weakest = self._weakest(running, asset, minutes, board)
                current = board.get((asset, minutes, weakest["variant"])) if weakest else None
                if current and current["roi_pessimistic"] is not None and (b["roi_pessimistic"] or -9) <= current["roi_pessimistic"]:
                    continue  # no better than the weakest one already running there
            added.append(dict(b, replaced=lab.describe(weakest["variant"]) if weakest else None))
        if not added:
            return
        try:
            self.push([(b["asset"], b["minutes"], b["variant"]) for b in added],
                      label_prefix="הוספה אוטומטית (שלב 3 מתוך 4): ", mode="sim", allow_unproven=True)
        except Exception as e:
            log.warning("Automatic add of candidates failed: %s", e)
            return
        log.warning("Lab: %d candidates added to the simulation", len(added))
        self.notifier.lab_candidates(added)

    def _stocks_auto_push(self, board):
        """The stock lab's brain, as the crypto lab's: with the automatic push to the simulation on, the
        best proven rule becomes the stock strategy (when it isn't already)."""
        if not (self.stocks and self.auto_push("sim")):
            return
        best = next((b for b in board if b["status"] == "proven"), None)
        current = (self.stocks.main() or {}).get("variant")
        if best and best["variant"] != current and (
                current is None or best["roi_pessimistic"] > ((next((b for b in board if b["variant"] == current), {}) or {})
                                                                 .get("roi_pessimistic") or -9)):
            self.stocks.set_main(best["variant"])
            log.warning("Stocks lab: %s proven, pushed into the simulation", best["variant"])
            self._apply_sim()  # (the owner's switch for the stock strategy in the simulation stays as they set it)

    def _on_proven(self, board):
        if getattr(self, "notifier", None) is None:
            return  # still starting up: the next refresh looks again
        proven = {_key(b["asset"], b["minutes"], b["variant"]): b for b in board if b["status"] == "proven"}
        raw = self.store.get_setting("lab_proven_seen")  # (not _json_setting: an empty list is not "never")
        seen = json.loads(raw) if raw else None
        self.store.set_setting("lab_proven_seen", json.dumps(sorted(set(seen or []) | set(proven))))
        if seen is None:
            return  # first run: what is proven already was there before this feature
        new = [b for k, b in proven.items() if k not in set(seen)]
        if not new:
            return
        pushed = {}
        new_keys = {(b["asset"], b["minutes"], b["variant"]) for b in new}
        for mode in ("sim", "live"):
            if not self.auto_push(mode):
                continue
            changes = [(c["asset"], c["minutes"], c["variant"]) for c in self.recommendation(mode)["changes"]
                       if (c["asset"], c["minutes"], c["variant"]) in new_keys]
            if changes:
                try:
                    self.push(changes, label_prefix="דחיפה אוטומטית: ", mode=mode)
                    pushed[mode] = changes
                except Exception as e:
                    log.warning("Automatic push (%s) failed: %s", mode, e)
        log.warning("Lab: %d strategies proven; pushed: %s", len(new), {m: len(c) for m, c in pushed.items()} or "none")
        self.notifier.lab_proven(new, pushed)

    def demote(self, asset, minutes, mode="sim"):
        main = [m for m in self.strategies_for(mode) if (m["asset"], m["minutes"]) != (asset, minutes)]
        if not main:
            raise ValueError("חייבת להישאר לפחות אסטרטגיה ראשית אחת")
        self._save_version(main, f"{asset.upper()} {minutes}m הוסר מהאסטרטגיה", "remove", mode=mode)
        self._save_for(mode, main)

    # Versions of each strategy (the simulation's, real money's): a snapshot each time the owner
    # changes it, so any earlier one can be restored. The first change also keeps what ran before it.
    @staticmethod
    def _version_keys(mode):
        return ("live_strategy_versions", "live_strategy_current") if mode == "live" else \
            ("strategy_versions", "strategy_current")

    def strategy_versions(self, mode="sim"):
        return self._json_setting(self._version_keys(mode)[0], [])

    def current_version(self, mode="sim"):
        versions = self.strategy_versions(mode)
        current = self.store.get_setting(self._version_keys(mode)[1])
        return int(current) if current else (versions[-1]["id"] if versions else None)

    def _save_version(self, main, label, kind, stats=None, stocks_variant=None, mode="sim"):
        versions = self.strategy_versions(mode)
        live = mode == "live"
        stock_now = (self.stocks.main() or {}).get("variant") if self.stocks and not live else None
        if not versions:
            since = self.store.get_setting("live_changed_at" if live else "main_changed_at", "0")
            first = {"id": 1, "ts": float(since or 0) or None, "label": "האסטרטגיה המקורית", "kind": "original",
                     "main": self.strategies_for(mode)}
            versions.append(first if live else dict(first, stocks=stock_now))
        new_id = max(v["id"] for v in versions) + 1
        version = {"id": new_id, "ts": time.time(), "label": label, "kind": kind, "main": main, "stats": stats or []}
        if not live:
            # None: the stock strategy stays as it is; "": it was removed.
            version["stocks"] = stock_now if stocks_variant is None else (stocks_variant or None)
        versions.append(version)
        keys = self._version_keys(mode)
        self.store.set_setting(keys[0], json.dumps(versions[-60:]))
        self.store.set_setting(keys[1], str(new_id))

    def versions_view(self, mode="sim"):
        """The versions, newest first, each with the strategies it took out (compared with the one
        before it) and whether they are connected again, for "put this strategy back"."""
        versions = self.strategy_versions(mode)
        now = {(m["asset"], m["minutes"], m["variant"]) for m in self.strategies_for(mode)}
        keys = lambda v: {(m["asset"], m["minutes"], m["variant"]) for m in v.get("main") or []}
        out = []
        for i, v in enumerate(versions):
            gone = sorted(keys(versions[i - 1]) - keys(v)) if i else []
            out.append(dict(v, removed=[list(k) for k in gone], removed_back=bool(gone) and all(k in now for k in gone)))
        return out[::-1]

    def rollback(self, version_id, mode="sim"):
        """Go back to an earlier version of a strategy (the owner's decision). Everything is
        checked first, so a rollback is applied whole or not at all."""
        version = next((v for v in self.strategy_versions(mode) if v["id"] == int(version_id)), None)
        if version is None:
            raise ValueError("גרסה לא קיימת")
        tracked = {(t.asset, t.minutes) for t in self.trackers}
        main = [m for m in version["main"] if (m["asset"], m["minutes"]) in tracked]
        if not main:
            raise ValueError("השווקים של הגרסה הזאת לא במעקב כרגע")
        stock_target = version.get("stocks") or None
        if stock_target and stock_target not in {v.key for v in stocks.VARIANTS}:
            raise ValueError("אסטרטגיית המניות של הגרסה הזאת כבר לא קיימת")
        self.store.set_setting(self._version_keys(mode)[1], str(version["id"]))
        if (mode == "sim" and self.stocks and "stocks" in version
                and stock_target != (self.stocks.main() or {}).get("variant")):
            self.stocks.set_main(stock_target)  # unchanged: its track record keeps counting
        unchanged = sorted((m["asset"], m["minutes"], m["variant"]) for m in self.strategies_for(mode)) == \
            sorted((m["asset"], m["minutes"], m["variant"]) for m in main)
        if not unchanged:
            self._save_for(mode, [dict(m, since=time.time()) for m in main])
        log.warning("Strategy (%s) rolled back to version %s", mode, version["id"])

    def recommendation(self, mode="sim"):
        """Should the owner push a new strategy now (to the simulation or to real money)? From the
        lab's stages: only a rule proven on data it wasn't picked on, and better than what runs
        on its market there now."""
        board = (self.lab or {}).get("board", [])
        running = self.strategies_for(mode)
        rows = {(b["asset"], b["minutes"], b["variant"]): b for b in board}
        on = {(m["asset"], m["minutes"], m["variant"]) for m in running}
        full = lambda key: sum(1 for m in running if (m["asset"], m["minutes"]) == key) >= self.max_rules()
        # What adding a rule to a full market would take out: its weakest one.
        dropped = {}
        best = {}
        for b in board:
            key = (b["asset"], b["minutes"])
            if b["status"] != "proven" or (*key, b["variant"]) in on or b.get("family") == "pair":
                continue
            current = None
            if full(key):
                weakest = self._weakest(running, *key, rows)
                current = rows.get((*key, weakest["variant"]))
                if (current and current["roi_pessimistic"] is not None
                        and (b["roi_pessimistic"] or -1) <= current["roi_pessimistic"]):
                    continue  # no better than the weakest one already running there
                dropped[key] = weakest["variant"]
            if key not in best or (b["oos_pessimistic"] or -1) > (best[key][0]["oos_pessimistic"] or -1):
                best[key] = (b, current)
        changes = [{"asset": b["asset"], "minutes": b["minutes"], "variant": b["variant"], "text": b["rule"],
                    "from_variant": dropped.get((b["asset"], b["minutes"])),
                    "from_text": lab.describe(dropped[(b["asset"], b["minutes"])]) if (b["asset"], b["minutes"]) in dropped else None,
                    "current_roi": cur["roi"] if cur else None,
                    **{k: b[k] for k in ("bets", "roi", "roi_pessimistic", "roi_recent", "oos_bets", "oos_roi",
                                         "oos_pessimistic")}}
                   for b, cur in best.values()]
        changes.sort(key=lambda c: -(c["oos_pessimistic"] or -1))
        need = self.cfg.lab_oos_min_bets
        leaders = [b for b in board if b["status"] in ("candidate", "promising")]
        leader = leaders[0] if leaders else None
        if changes:
            top = changes[0]
            score = int(min(99, 75 + max(0.0, top["oos_pessimistic"] or 0) * 250))
            signals = [
                {"ok": True, "text": f"הוכחה על נתונים חדשים: {top['oos_bets']} הימורים"},
                {"ok": (top["oos_roi"] or 0) > 0, "text": f"תשואה על הנתונים החדשים: {(top['oos_roi'] or 0) * 100:+.1f}%"},
                {"ok": (top["oos_pessimistic"] or 0) > 0, "text": f"גם בתרחיש הפסימי: {(top['oos_pessimistic'] or 0) * 100:+.1f}%"},
                {"ok": top["current_roi"] is None or (top["roi"] or 0) > top["current_roi"],
                 "text": "טובה מהאסטרטגיה הנוכחית בשוק הזה" if top["current_roi"] is not None else "שוק חדש לאסטרטגיה הראשית"},
                {"ok": (top["roi_recent"] or 0) > 0, "text": "רווחית גם לאחרונה"},
            ]
            return {"verdict": "push", "score": score, "changes": changes, "signals": signals, "leader": None,
                    "need": need}
        if leader:
            progress = min(1.0, leader["oos_bets"] / need) if leader["status"] == "candidate" else 0.0
            positive = (leader["oos_roi"] or 0) > 0
            score = int(15 + (45 * progress if positive else 10 * progress)) if leader["status"] == "candidate" else 12
        else:
            progress, positive, score = 0.0, False, 4
        signals = [{"ok": False, "text": "אין עדיין אסטרטגיה מוכחת"}]
        if leader:
            signals.append({"ok": leader["status"] == "candidate",
                            "text": "המובילה בבדיקה על נתונים חדשים" if leader["status"] == "candidate"
                            else "המובילה עוד לא עברה לבדיקה על נתונים חדשים"})
            if leader["status"] == "candidate":
                signals.append({"ok": positive, "text": f"על הנתונים החדשים: {(leader['oos_roi'] or 0) * 100:+.1f}%"
                                                        f" ({leader['oos_bets']} מתוך {need} הימורים)"})
        signals.append({"ok": self.calibration.get("applied", False),
                        "text": "הכיול האוטומטי פעיל" if self.calibration.get("applied") else "הכיול האוטומטי עוד אוסף נתונים"})
        return {"verdict": "wait", "score": score, "changes": [], "signals": signals, "need": need,
                "leader": {k: leader[k] for k in ("asset", "minutes", "variant", "rule", "status", "bets", "roi",
                                                   "oos_bets", "oos_roi")} if leader else None,
                "progress": progress}

    # Which main strategies run in the simulation (the owner's choice). Real money mirrors
    # the simulation's signals, so a strategy that doesn't run here can't trade real money.
    def sim_strategies(self):
        has_stocks = bool(self.stocks and self.stocks.main())
        stored = self._json_setting("sim_strategies", {})
        return {"crypto": bool(stored.get("crypto", True)), "stocks": bool(stored.get("stocks", has_stocks)) and has_stocks}

    def set_sim_strategies(self, crypto, stocks_on, stocks_variant=None):
        if stocks_on and stocks_variant:
            self.push_stocks(stocks_variant)
        if stocks_on and not (self.stocks and self.stocks.main()):
            raise ValueError("צריך לבחור אסטרטגיית מניות")
        self.store.set_setting("sim_strategies", json.dumps({"crypto": bool(crypto), "stocks": bool(stocks_on)}))
        self._apply_sim()
        log.warning("Simulation runs: crypto %s, stocks %s", "on" if crypto else "off", "on" if stocks_on else "off")

    def _apply_sim(self):
        on, limits = self.sim_strategies(), self.sim_limits()
        for t in self.trackers:
            t.sim_on = on["crypto"]
            t.can_open = self.can_open
            if t.sim_stake != limits["stake"]:
                t.sim_stake = limits["stake"]
                t._set_market_cfg(t.market)
        if self.stocks:
            self.stocks.enabled = on["stocks"]
            self.stocks.can_open = self.can_open
            self.stocks.sim_stake = limits["stake"]

    # The simulation's amount and protections (the owner's settings; real money has its own).
    # The protections apply only while "exactly like the lab" is off (see lab_exact).
    def sim_limits(self):
        stored = self._json_setting("sim_limits", {})
        max_open = stored.get("max_open") or {}
        return {"stake": float(stored.get("stake") or self.cfg.stake_usd),
                "daily_loss": float(stored["daily_loss"]) if stored.get("daily_loss") else None,
                # Bitcoin, Ether and Solana move together: same-direction bets in the same window are
                # mostly one bet. Default 1; 0 or empty in the settings means no cap.
                "same_direction": int(stored["same_direction"]) if stored.get("same_direction") is not None else 1,
                "max_open": {n: (int(max_open[n]) if max_open.get(n) else None) for n in ("crypto", "stocks")}}

    def set_sim_limits(self, stake=None, daily_loss=None, max_open=None, same_direction=None):
        limits = self.sim_limits()
        if same_direction is not None:
            limits["same_direction"] = max(0, int(same_direction))
        if stake is not None:
            if not 1 <= float(stake) <= 10_000:
                raise ValueError("סכום לטרייד: בין $1 ל-$10,000")
            limits["stake"] = float(stake)
        if daily_loss is not None:
            limits["daily_loss"] = float(daily_loss) if float(daily_loss) > 0 else None
        if max_open is not None:
            for name, n in max_open.items():
                if name in limits["max_open"]:
                    limits["max_open"][name] = int(n) if n and int(n) > 0 else None
        self.store.set_setting("sim_limits", json.dumps(limits))
        self._apply_sim()

    def can_open(self, strategy, stake, side=None, window=None):
        """Room for one more simulated main-strategy trade: under the strategy's open-trade cap,
        under the same-direction cap for crypto windows, and under today's loss limit (losses
        so far plus everything still at stake). None of it while the simulation runs exactly like
        the lab. The day's loss limit never stops the simulation: passing it shows in red."""
        limits = self.sim_limits()
        exact = self.lab_exact()["sim"]
        which = stats.STRATEGY_SQL[strategy]
        if not exact and strategy == "crypto" and side and window is not None and limits["same_direction"]:
            same = self.store._x("SELECT COUNT(*) FROM bets WHERE mode = 'paper' AND status = 'filled' AND minutes > 0"
                                 " AND window_start = ? AND side = ?", (window, side))[0][0]
            if same >= limits["same_direction"]:
                return False
        cap = None if exact else limits["max_open"].get(strategy)
        if cap is not None:
            open_now = self.store._x("SELECT COUNT(*) FROM bets WHERE mode = 'paper' AND status = 'filled'"
                                     f" AND pnl IS NULL{which}")[0][0]
            if open_now >= cap:
                return False
        # (the day's loss limit doesn't stop the simulation: passing it only shows in red)
        return True

    def strategy_filter(self):
        """Which bets the summaries count: both main strategies, or only the one that runs."""
        on = self.sim_strategies()
        if on["crypto"] and not on["stocks"]:
            return "crypto"
        if on["stocks"] and not on["crypto"]:
            return "stocks"
        return None

    # The stock market's main strategy (pushed from the lab's stocks tab).
    def push_stocks(self, variant):
        if not self.stocks:
            raise ValueError("ניסוי המניות כבוי")
        if variant not in {v.key for v in stocks.VARIANTS}:
            raise ValueError("אסטרטגיה לא מוכרת")
        self._save_version(self.main_strategies(), f"מניות: {stocks.describe(variant)}", "push_stocks",
                           stocks_variant=variant)
        self.stocks.set_main(variant)
        on = self.sim_strategies()
        self.store.set_setting("sim_strategies", json.dumps({"crypto": on["crypto"], "stocks": True}))
        self._apply_sim()
        log.warning("Stock strategy is now %s", variant)

    def remove_stocks(self):
        if self.stocks and self.stocks.main():
            self._save_version(self.main_strategies(), "מניות: הוסרה", "remove_stocks", stocks_variant="")
            self.stocks.set_main(None)

    def mode(self):
        """The whole system follows one mode: real money when Live is on, else the simulation."""
        return "live" if self.live.armed() and not self.live.approval() else "paper"  # (approving: the simulation's view)

    def set_mode(self, live, confirmed=False, keep_daily=False, approval=False):
        if not confirmed:
            raise ValueError("צריך אישור")
        self.live.arm(bool(live), override=True, keep_daily=keep_daily, approval=bool(approval))

    # The money strip, per mode: the amount for each trade, the day's loss limit, and how many
    # entries go into each approved trade. Each has the system's value (from the data) and,
    # when the owner typed one, the owner's, which then rules until "back to the system's values".
    MONEY_KEYS = ("stake", "daily_loss", "copies", "rr", "round_cap")
    # The floor (31.10.2026, the owner's real trades: the cheap side, 5-32c, bought near the end won 0 of 23, -$102):
    # real money's strategies buy no share under it (the owner's own buys, the guard's and the join's still do). The
    # owner: "the system should do it by itself, as part of the research": the chains study (chains.py) sets it from
    # the strategies' own trades every half hour; until its first pass, this. The simulation and the lab keep buying.
    MIN_PRICE_CENTS = 35

    def price_floor(self):
        F = ((getattr(self, "chains", None) or {}).get("floor")) or {}
        return F.get("cents") if "cents" in F else self.MIN_PRICE_CENTS

    # ---------- "החכמה" (the owner, 31.10.2026; smart.py): one strategy that reads its coin's market by itself ----------
    SMART = "החכמה"
    SMART_EVERY = 1800

    def add_smart(self):
        """Once: החכמה into the simulation on every coin's 5- and 15-minute rounds, and into real money paused (the owner
        switches real money on; even then it trades only where it is proven). Taken out, it stays out."""
        if self.store.get_setting("smart_added"):
            return []
        now, added = time.time(), []
        for mode in ("sim", "live"):
            main = [dict(x) for x in self.strategies_for(mode)]
            new = []
            for a in self.cfg.assets:
                for m in (5, 15):
                    v = lab.smart_for(m).key
                    if not any((x["asset"], x["minutes"], x["variant"]) == (a, m, v) for x in main):
                        self.set_strategy_name(a, m, v, self.SMART)
                        main.append(dict({"asset": a, "minutes": m, "variant": v, "since": now}, **({"paused": True} if mode == "live" else {})))
                        new.append((a, m))
            if new:
                self._save_version(main, self.SMART, "push", [], mode=mode)
                self._save_for(mode, main)
            added += [(mode,) + x for x in new]
        self.store.set_setting("smart_added", "1")
        log.warning("%s added: %s", self.SMART, added)
        return added

    # The owner, 18.11.2026: "we went through a great many versions and analyses. Out of real money: every strategy there.
    # In the simulation: only the best and improved ones; throw the rest out. Only strategies that can be run, moved to
    # real money, paused: not one that is there just to compare." On his own trades (45 days, the export of 18.11.2026):
    # החכמה made nothing in any cut (the simulation, every coin together: -1.8% on 857 trades; the lab: -11%), and החכמה
    # הקלאסית was there only to compare; the winner (BTC 5m, 12 points in the last two minutes) is the one rule with a
    # record, its version with the model 70% sure, looking from 180 seconds, the best measured in the lab (+9.2% on 759),
    # and a later start (80 seconds) the lead from its own trades, in the lab from now. Once; the versions kept before
    # it can be restored from the versions list.
    TIDY_SIM = (("btc", 5, "twap|0.12|10-120", ""), ("btc", 5, "twap|0.12|10-180|c70", "המנצחת · סיכוי 70%"),
                ("btc", 5, "twap|0.12|10-80", "המנצחת · כניסה מאוחרת"))

    def tidy_strategies(self, existing=True):
        if self.store.get_setting("tidy_1811"):
            return None
        self.store.set_setting("tidy_1811", str(time.time()))
        if not existing:
            return None  # (a new system: its own beginning, nothing to put in order)
        now, had = time.time(), self.main_strategies()
        names, sim = self.strategy_names(), []
        for a, m, v, name in self.TIDY_SIM:
            if not any((t.asset, t.minutes) == (a, m) for t in self.trackers):
                continue
            old = next((x for x in had if (x["asset"], x["minutes"], x["variant"]) == (a, m, v)), None)
            sim.append({k: x for k, x in old.items() if k != "paused"} if old else {"asset": a, "minutes": m, "variant": v, "since": now})
            if name and not names.get(_key(a, m, v)):
                self.set_strategy_name(a, m, v, name)
            self._set_deleted((a, m, v), False)
        # (the taken-out lists of both: dozens of old versions, each still a row; the lab's own table keeps every rule)
        self.store.set_setting("removed_strategies", json.dumps({"sim": [], "live": []}))
        self._save_version(sim, "סידור: בסימולציה רק המנצחת והגרסאות המשופרות שלה", "push", [], mode="sim")
        self._save_for("sim", sim)
        self._save_version([], "סידור: כל האסטרטגיות הוצאו מהכסף האמיתי", "remove", mode="live")
        self._save_for("live", [])
        log.warning("Strategies put in order: the simulation %s; real money none", [x["variant"] for x in sim])
        return {"sim": sim, "live": []}

    # The owner, 19.11.2026 (asleep, the work left for the night): "research it far deeper and build one strategy that
    # knows how to come into the right trades and then close both sides so that it wins. Build it a brain. When you
    # finish, put it in the simulation." hedge.py's kind D, where the night's research said its bids have room: the
    # thin coins' rounds (their books stand wide for minutes; the big coins' 1c books leave it no level of its own, and
    # there it simply never bids). Once: taken out, it stays out.
    BRAIN = "שני הצדדים · המוח"
    BRAIN_SIM = (("doge", 5), ("hype", 5), ("bnb", 5), ("doge", 15), ("hype", 15), ("bnb", 15))

    def add_brain(self):
        # ("_2": its first hours ran from a round's first seconds; the recording said not to, and the rule's name
        # carries its window, so the one put in first is taken out for the one that waits)
        if self.store.get_setting("brain_added_2"):
            return []
        first = bool(self.store.get_setting("brain_added"))
        self.store.set_setting("brain_added", str(time.time()))
        self.store.set_setting("brain_added_2", str(time.time()))
        now, new = time.time(), []
        main = [dict(x) for x in self.main_strategies()]
        if first:
            old = [x for x in main if x["variant"].startswith("bothD")]
            main = [x for x in main if not x["variant"].startswith("bothD")]
            for x in old:
                self.set_strategy_name(x["asset"], x["minutes"], x["variant"], "")
                self.set_star(x["asset"], x["minutes"], x["variant"], False)
            if not old:
                return []  # (the owner took it out: it stays out)
        for a, m in self.BRAIN_SIM:
            v = lab.brain_for(m).key
            if not any((t.asset, t.minutes) == (a, m) for t in self.trackers):
                continue
            if not any((x["asset"], x["minutes"], x["variant"]) == (a, m, v) for x in main):
                self.set_strategy_name(a, m, v, self.BRAIN)
                self.set_star(a, m, v, True)
                self._set_deleted((a, m, v), False)
                main.append({"asset": a, "minutes": m, "variant": v, "since": now})
                new.append((a, m))
        if new:
            self._save_version(main, self.BRAIN, "push", [], mode="sim")
            self._save_for("sim", main)
        log.warning("%s into the simulation: %s", self.BRAIN, new)
        return new

    SMART_MAKER = "החכמה · עושה שוק"

    def add_smart_maker(self):
        """Once (the owner, 02.11.2026: "when it's ready, into the simulation"): החכמה · עושה שוק into the simulation on every
        coin's 5- and 15-minute rounds, beside החכמה. Taken out, it stays out."""
        if self.store.get_setting("smart_maker_added"):
            return []
        now, new = time.time(), []
        main = [dict(x) for x in self.strategies_for("sim")]
        for a in self.cfg.assets:
            for m in (5, 15):
                v = lab.smart_maker_for(m).key
                if not any((x["asset"], x["minutes"], x["variant"]) == (a, m, v) for x in main):
                    self.set_strategy_name(a, m, v, self.SMART_MAKER)
                    main.append({"asset": a, "minutes": m, "variant": v, "since": now})
                    new.append((a, m))
        if new:
            self._save_version(main, self.SMART_MAKER, "push", [], mode="sim")
            self._save_for("sim", main)
        self.store.set_setting("smart_maker_added", "1")
        log.warning("%s added: %s", self.SMART_MAKER, new)
        return new

    SMART_CLASSIC = "החכמה הקלאסית"

    def add_smart_classic(self):
        """Once (the panel, 04.11.2026, the owner agreeing): החכמה הקלאסית into the simulation on every market where החכמה
        runs there, beside it, to compare the two on the same rounds. Taken out, it stays out."""
        if self.store.get_setting("smart_classic_added"):
            return []
        now = time.time()
        main = [dict(x) for x in self.strategies_for("sim")]
        have = set()
        for x in main:
            try:
                if lab.is_smart(lab.Variant.from_key(x["variant"])):
                    have.add((x["asset"], int(x["minutes"])))
            except (ValueError, IndexError):
                continue
        new = []
        for a, m in sorted(have):
            v = lab.smart_classic_for(m).key
            if not any((x["asset"], x["minutes"], x["variant"]) == (a, m, v) for x in main) and not self._removed_from("sim", (a, m, v)):
                self.set_strategy_name(a, m, v, self.SMART_CLASSIC)
                main.append({"asset": a, "minutes": m, "variant": v, "since": now})
                new.append((a, m))
        if new:
            self._save_version(main, self.SMART_CLASSIC, "push", [], mode="sim")
            self._save_for("sim", main)
        self.store.set_setting("smart_classic_added", str(now))
        log.warning("%s added: %s", self.SMART_CLASSIC, new)
        return new

    def pause_smart_maker(self):
        """Once (the panel, 04.11.2026, the owner agreeing): החכמה · עושה שוק paused in the simulation. It bid at its own
        careful value with no margin, so it was filled just when the price fell through it (6-7c with under a minute
        left), and nothing checked its record. Paused, not removed: it can be resumed from the strategies."""
        if self.store.get_setting("smart_maker_paused"):
            return []
        main = [dict(x) for x in self.strategies_for("sim")]
        hit = []
        for x in main:
            try:
                if lab.is_smart_maker(lab.Variant.from_key(x["variant"])) and not x.get("paused"):
                    x["paused"] = True
                    hit.append((x["asset"], x["minutes"]))
            except (ValueError, IndexError):
                continue
        if hit:
            self._save_version(main, f"{self.SMART_MAKER}: הושהה", "push", [], mode="sim")
            self._save_for("sim", main)
        self.store.set_setting("smart_maker_paused", "1")
        log.warning("%s paused: %s", self.SMART_MAKER, hit)
        return hit

    def resume_smart_maker(self):
        """Once (the owner, 07.11.2026: "fix it"): with its fix (Tracker.MAKER_ROOM), back into the simulation where it was
        paused, its record counted from now (smart_maker_resumed), so the new one is judged on its own."""
        if self.store.get_setting("smart_maker_resumed"):
            return []
        now = time.time()
        main = [dict(x) for x in self.strategies_for("sim")]
        hit = []
        for x in main:
            try:
                if lab.is_smart_maker(lab.Variant.from_key(x["variant"])) and x.get("paused"):
                    x["paused"] = False
                    hit.append((x["asset"], x["minutes"]))
            except (ValueError, IndexError):
                continue
        if hit:
            self._save_version(main, f"{self.SMART_MAKER}: חזרה עם התיקון", "push", [], mode="sim")
            self._save_for("sim", main)
        self.store.set_setting("smart_maker_resumed", str(now))
        self.store.set_setting("smart_maker_verdict", None)
        log.warning("%s resumed: %s", self.SMART_MAKER, hit)
        return hit

    MAKER_PROOF = 40  # its trades settled since the fix before its record may pause it

    def _maker_since(self):
        try:
            return float(self.store.get_setting("smart_maker_resumed") or 0)
        except (TypeError, ValueError):
            return 0.0

    def _maker_verdict(self, now=None):
        """Its record since the fix: once MAKER_PROOF of its trades settled and their sum is a loss, it pauses itself (and
        says so on its card), never losing on in silence as before; the owner can resume it. None while it collects."""
        now = now or time.time()
        since = self._maker_since()
        if not since or self.store.get_setting("smart_maker_verdict"):
            return None
        keys = tuple(lab.smart_maker_for(m).key for m in (5, 15))
        n, pnl, paid = self.store._x(
            "SELECT COUNT(*), COALESCE(SUM(pnl), 0), COALESCE(SUM(cost + fee), 0) FROM bets WHERE variant IN (?, ?)"
            " AND mode = 'paper' AND status = 'filled' AND pnl IS NOT NULL AND ts >= ?", keys + (since,))[0]
        if n < self.MAKER_PROOF or pnl >= 0:
            return None
        main = [dict(x) for x in self.strategies_for("sim")]
        hit = False
        for x in main:
            try:
                if lab.is_smart_maker(lab.Variant.from_key(x["variant"])) and not x.get("paused"):
                    x["paused"] = hit = True
            except (ValueError, IndexError):
                continue
        if hit:
            self._save_version(main, f"{self.SMART_MAKER}: הושהתה לבד (הפסידה)", "push", [], mode="sim")
            self._save_for("sim", main)
        verdict = {"ts": now, "n": n, "pnl": round(pnl, 2), "paid": round(paid, 2)}
        self.store.set_setting("smart_maker_verdict", json.dumps(verdict))
        log.warning("%s paused itself: %s", self.SMART_MAKER, verdict)
        return verdict

    def add_smart_coins(self):
        """Once (the owner, 02.11.2026: "many trades, not one every few hours"; the panel): החכמה on every coin the bot
        records (xrp, doge, bnb, hype beside btc, eth, sol), 5- and 15-minute rounds: into the simulation, and paused into
        real money. Its own check decides where it trades: a coin with no edge on days it never saw stays "off"."""
        if self.store.get_setting("smart_coins_added"):
            return []
        now, added = time.time(), []
        for mode in ("sim", "live"):
            main = [dict(x) for x in self.strategies_for(mode)]
            new = []
            for a in self.cfg.lab_assets:
                for m in (5, 15):
                    if m not in self.cfg.lab_minutes:
                        continue
                    v = lab.smart_for(m).key
                    if not any((x["asset"], x["minutes"], x["variant"]) == (a, m, v) for x in main) \
                            and not self._removed_from(mode, (a, m, v)):
                        self.set_strategy_name(a, m, v, self.SMART)
                        main.append(dict({"asset": a, "minutes": m, "variant": v, "since": now}, **({"paused": True} if mode == "live" else {})))
                        new.append((a, m))
            if new:
                self._save_version(main, f"{self.SMART}: עוד מטבעות", "push", [], mode=mode)
                self._save_for(mode, main)
            added += [(mode,) + x for x in new]
        self.store.set_setting("smart_coins_added", "1")
        log.warning("%s on more coins: %s", self.SMART, added)
        return added

    def _removed_from(self, mode, key):
        try:
            return [list(k) for k in ((self.removed_strategies() or {}).get(mode) or [])].count(list(key)) > 0
        except Exception:
            return False

    def _smart_maker_view(self):
        """החכמה · עושה שוק against החכמה, the last 7 days of the simulation, by market (kept 30 seconds): trades, how many
        won against what their price asked, the profit; and its bids placed and filled since the start."""
        hit = self.__dict__.get("_smart_maker_cache")
        now = time.time()
        if hit and now - hit[0] < 30:
            return hit[1]
        out = {}
        # (since its fix, when that is within the 7 days: both on the same rounds, the old maker's trades left out)
        since = max(now - 7 * 86400, self._maker_since())
        for kind, fn in (("maker", lab.smart_maker_for), ("taker", lab.smart_for)):
            keys = tuple(fn(m).key for m in (5, 15))
            for a, m, n, w, expect, pnl, paid in self.store._x(
                    "SELECT asset, minutes, COUNT(*), SUM(pnl > 0), SUM((cost + fee) / shares), SUM(pnl), SUM(cost + fee)"
                    " FROM bets WHERE variant IN (?, ?) AND mode = 'paper' AND status = 'filled' AND pnl IS NOT NULL"
                    " AND shares > 0 AND ts >= ? GROUP BY asset, minutes", keys + (since,)):
                out.setdefault(f"{a}|{m}", {})[kind] = {"n": n, "wins": w or 0, "expect": expect or 0.0, "pnl": pnl or 0.0,
                                                        "paid": paid or 0.0}
        for t in self.trackers:
            if t.smart_bids["placed"]:
                out.setdefault(f"{t.asset}|{t.minutes}", {})["bids"] = dict(t.smart_bids)
        self._smart_maker_cache = (now, out)
        return out

    def _smart_markets(self):
        out = set()
        for mode in ("sim", "live"):
            for x in self.strategies_for(mode):
                try:
                    v = lab.Variant.from_key(x["variant"])
                    if lab.is_smart(v) or lab.is_smart_maker(v) or lab.is_smart_classic(v):
                        out.add((x["asset"], int(x["minutes"])))
                except (ValueError, IndexError):
                    continue
        return out

    def _smart_tick(self, now=None, apart=True):
        """The study every SMART_EVERY (in its own process), and every pass the state each market trades on now (the
        weekend comes and goes, the guard reads the trades just settled, the floor moves)."""
        now = now or time.time()
        markets = self._smart_markets()
        S = self.smart or {}
        ran = False
        if not getattr(self, "_smart_now", None):
            # (after a restart: the last fit at once, never blind while the next check runs for minutes; 01.11.2026, it
            # said "no fit" and stood still on every market until the check ended)
            self._apply_smart(now)
        # (and at once when a market has none of it yet, or the committee changed: 02.11.2026, four new coins waited half
        # an hour for their first fit, and every deploy started the half hour again)
        fresh = set(markets) <= {(M.get("asset"), int(M.get("minutes") or 0)) for M in (S.get("markets") or {}).values()} \
            and S.get("names") == list(smart.NAMES) and (S.get("built") or 0) >= (S.get("rounds") or 0)  # (history still building: on)
        if markets and now - (S.get("ts") or 0) >= (600 if S.get("error") else self.SMART_EVERY if fresh else 0):
            self._smart_running = now
            heavy = getattr(self, "_heavy", None) or threading.Lock()
            try:
                with heavy:
                    now = time.time() if apart else now  # (after waiting its turn)
                    self._smart_running = now
                    self.store.set_setting("smart_started", str(now))
                    # (the model error the last check measured, so this one tries the rule that trades)
                    u_prev = S.get("u") if S.get("bands") == list(smart.BANDS) else None
                    args = (self.cfg.db_path, now, sorted(markets), self.cfg.fee_rate, self.cfg.fee_exponent, self.price_floor() / 100,
                            u_prev)
                    out = smart.study_apart(*args) if apart else smart.study_db(*args)
                # (when it last succeeded and how long it took: 03.11.2026, a check that failed for a day showed only
                # "the next check will include this market")
                out.update(ok_ts=now, took=round(time.time() - now), fails=0)
                self.smart = out
                self.store.set_setting("smart_last", json.dumps(out))
                self.store.set_setting("smart_status", "{}")
                ran = True
                self._smart_mail(False)
            except Exception as e:
                log.warning("Smart study: %s", e)
                self.smart = dict(S, ts=now, error=f"{type(e).__name__}: {e}"[:200], fails=int(S.get("fails") or 0) + 1,
                                  took=round(time.time() - now))
                self.store.set_setting("smart_status", json.dumps({"fails": self.smart["fails"], "error": self.smart["error"]}))
                self._smart_mail(True)
            finally:
                self._smart_running = None
                self.store.set_setting("smart_started", "")
        self._apply_smart(now)
        try:
            self._maker_verdict(now)
        except Exception as e:
            log.warning("Smart maker's record: %s", e)
        return ran

    def _smart_mail(self, failing):
        """The owner's mail about החכמה's check (notify.smart_check_mail): once when it keeps failing, once when it's back.
        Not a red-banner problem: the system goes on trading meanwhile (04.11.2026)."""
        n = getattr(self, "notifier", None)
        if n is None or not hasattr(n, "smart_check_mail"):
            return
        S = self.smart or {}
        try:
            n.smart_check_mail(failing, S.get("error"), S.get("fails") or 0, S.get("ok_ts"))
        except Exception as e:
            log.warning("Smart check mail: %s", e)

    def _smart_guard(self):
        """The guard (smart.money_guard): per market, its last rounds against what their price asked them to win.
        {(asset, minutes): {n, wins, expect, z}}."""
        keys = tuple(lab.smart_for(m).key for m in (5, 15))
        rank = {"live": 0, "paper": 1, "guarded": 2}
        by = {}
        for a, m, w, mode, shares, cost, fee, pnl in self.store._x(
                "SELECT asset, minutes, window_start, mode, shares, cost, fee, pnl FROM bets WHERE variant IN (?, ?)"
                " AND mode IN ('paper', 'live', 'guarded') AND status = 'filled' AND pnl IS NOT NULL AND shares > 0"
                " AND COALESCE(winner, '') != 'sold'"  # (sold by the smart exit: not a loss of the side's chance)
                " AND ts >= ? ORDER BY ts", keys + (time.time() - 14 * 86400,)):
            k = (a, int(m), w)  # (one a round: real money's when it has one)
            if k not in by or rank[mode] < by[k][0]:
                by[k] = (rank[mode], (min(0.999, (cost + fee) / shares), pnl > 0))
        per = {}
        for (a, m, w), (_, x) in sorted(by.items(), key=lambda kv: kv[0][2]):
            per.setdefault((a, m), []).append(x)
        return {k: smart.money_guard(v) for k, v in per.items()}

    def _apply_smart(self, now=None):
        now = now or time.time()
        S = self.smart or {}
        guard = self._smart_guard()
        alarm = set(self._smart_alarm)
        for key in list(alarm):
            if key not in guard:
                alarm.discard(key)
        for key, g in guard.items():
            z = g.get("z")
            if g["n"] >= smart.GUARD_MIN and z is not None and z <= smart.GUARD_STOP:
                alarm.add(key)
            elif key in alarm and (g["n"] < smart.GUARD_MIN or z is None or z > smart.GUARD_GO):
                alarm.discard(key)
        if alarm != self._smart_alarm:
            self._smart_alarm = alarm
            self.store.set_setting("smart_alarm", json.dumps(sorted(alarm)))
        wk = smart.weekend(now)
        floor = self.price_floor() / 100
        self._smart_now = {}
        C = S.get("classic") or {}
        same_bands = S.get("bands") == list(smart.BANDS)
        try:
            exits = self._smart_exits()
        except Exception as e:
            log.warning("Smart exits: %s", e)
            exits = {}
        for t in self.trackers:
            key = (t.asset, t.minutes)
            t.smart_exit_on = bool((exits.get(f"{t.asset}|{t.minutes}") or {}).get("active"))
            K = (C.get("markets") or {}).get(f"{t.asset}|{t.minutes}")
            if K and K.get("beta"):
                cstate, cwhy = smart.state_of(K.get("wf"), wk, False)
                t.smart_classic = {"beta": K["beta"], "cov": K.get("cov"), "scale": K.get("scale") or {}, "state": cstate,
                                   "why": cwhy, "alarm": False, "cells": (C.get("cells") or []) if same_bands else [],
                                   "slip": tuple(S.get("slip") or ()) if same_bands else (0.0,) * smart.NB,
                                   "live_closed": (S.get("live_closed") or []) if same_bands else [],
                                   "own_closed": [], "own": [], "u": smart.CLASSIC_U, "floor": floor}
            else:
                t.smart_classic = None
            M = (S.get("markets") or {}).get(f"{t.asset}|{t.minutes}")
            if not M or not M.get("beta"):
                t.smart = None
                continue
            state, why = smart.state_of(M.get("wf"), wk, key in alarm)
            if state == "off" and not (M.get("wf") or {}).get("n") and S.get("rounds") and (S.get("built") or 0) < S["rounds"]:
                # (its history still being built, a part each check: say so, and how far, 03.11.2026)
                why = (f"בונה את ההיסטוריה של השווקים ({int(100 * (S.get('built') or 0) / S['rounds'])}% מהסבבים): "
                       "נכנסת ברגע שתהיה לה בדיקה על ימים שלא ראתה")
            g = guard.get(key)
            self._smart_now[key] = {"state": state, "why": why, "guard": [g["wins"], g["expect"], g["n"]] if g else None,
                                    "alarm": key in alarm}
            same = S.get("bands") == list(smart.BANDS)  # (a check from before the bands changed: its band lessons wait for the next)
            t.smart = {"beta": M["beta"], "cov": M.get("cov"), "scale": M.get("scale") or {}, "state": state, "why": why,
                       "alarm": key in alarm, "cells": (S.get("cells") or []) if same else [],
                       "slip": tuple(S.get("slip") or ()) if same else (0.0,) * smart.NB,
                       "live_closed": (S.get("live_closed") or []) if same else [],
                       "own_closed": (S.get("own_closed") or []) if same else [], "own": (S.get("own") or []) if same else [],
                       "u": (S.get("u") or None) if same else None,
                       "floor": floor}

    def smart_view(self):
        """What the owner sees of החכמה: by market, its state now and why, the check on days it never saw (weekdays and
        the weekend apart), what its fit leans on, the guard; and what real money taught it."""
        S = self.smart or {}
        now_by = getattr(self, "_smart_now", None) or {}
        markets = []
        for k, M in sorted((S.get("markets") or {}).items()):
            key = (M["asset"], int(M["minutes"]))
            N = now_by.get(key) or {}
            markets.append({"asset": M["asset"], "minutes": M["minutes"], "state": N.get("state") or "off",
                            "why": N.get("why") or "", "wf": M.get("wf") or {}, "loss_gain": M.get("loss_gain"),
                            "samples": M.get("samples"), "weights": dict(zip(smart.NAMES, M.get("beta") or [])),
                            "guard": N.get("guard"), "alarm": N.get("alarm", False)})
        diag = {}
        for t in self.trackers:
            if (t.asset, t.minutes) in {(m["asset"], m["minutes"]) for m in markets}:
                d = dict(t.smart_diag or {})
                best = d.get("best")
                diag[f"{t.asset}|{t.minutes}"] = {"why": d.get("why"), "at": d.get("at"), "votes": d.get("votes"),
                                                   "age": round(time.time() - d["at"]) if d.get("at") else None,
                                                   "best": best[0] if best and time.time() - best[1] <= 3600 else None}
        for m in markets:
            m["now"] = diag.get(f"{m['asset']}|{m['minutes']}") or {}
            m["now"]["text"] = self.SMART_WHY.get(m["now"].get("why"))
        trades = self._smart_trades()
        guarded = self._smart_guarded()
        for m in markets:
            m["guarded"] = guarded.get(f"{m['asset']}|{m['minutes']}")
        try:
            verdict = json.loads(self.store.get_setting("smart_maker_verdict") or "null")
        except (TypeError, ValueError):
            verdict = None
        maker_fix = {"since": self._maker_since() or None, "verdict": verdict, "need": self.MAKER_PROOF,
                     "room": Tracker.MAKER_ROOM, "least": Tracker.MAKER_MIN, "last": Tracker.MAKER_LAST}
        return {"maker_fix": maker_fix, "maker": self._smart_maker_view(), "exits": self._smart_exits(), "classic": self._smart_classic_view(S),
                "mood": self._smart_mood(S, markets, trades), "trades": trades, "guarded": guarded, "own": S.get("own") or [], "own_closed": S.get("own_closed") or [], "running": getattr(self, "_smart_running", None),
                "ts": S.get("ts"), "error": S.get("error"), "rows": S.get("rows"), "tests": S.get("tests"),
                "ok_ts": S.get("ok_ts"), "took": S.get("took"), "fails": S.get("fails") or 0,
                "built": S.get("built"), "rounds": S.get("rounds"),
                "live": S.get("live") or [], "cells": S.get("cells") or [], "markets": markets,
                "every": self.SMART_EVERY, "installed": [list(x) for x in sorted(self._smart_markets())],
                "weekend": smart.weekend(time.time()), "z": smart.Z, "need": {"days": smart.NEED_DAYS, "trades": smart.NEED_TRADES}}

    def _smart_classic_view(self, S):
        """החכמה הקלאסית beside החכמה (the panel, 04.11.2026): each market's state, and both versions' simulated trades since
        the classic joined, on the same rounds (kept 30 seconds)."""
        hit = self.__dict__.get("_smart_classic_cache")
        now = time.time()
        if hit and now - hit[0] < 30:
            return hit[1]
        since = float(self.store.get_setting("smart_classic_added") or now)
        wk = smart.weekend(now)
        markets = []
        for k, K in sorted(((S.get("classic") or {}).get("markets") or {}).items()):
            st, why = smart.state_of(K.get("wf"), wk, False)
            markets.append({"asset": K["asset"], "minutes": K["minutes"], "state": st, "why": why, "wf": K.get("wf") or {}})
        vs = {}
        for name, mk in (("smart", lab.smart_for), ("classic", lab.smart_classic_for)):
            keys = tuple(mk(m).key for m in (5, 15))
            n, settled, wins, pnl, paid, refused = self.store._x(
                "SELECT SUM(status = 'filled'), SUM(status = 'filled' AND pnl IS NOT NULL), SUM(status = 'filled' AND pnl > 0),"
                " COALESCE(SUM(CASE WHEN status = 'filled' THEN pnl END), 0),"
                " COALESCE(SUM(CASE WHEN status = 'filled' AND pnl IS NOT NULL THEN cost + fee END), 0), SUM(status = 'rejected')"
                " FROM bets WHERE variant IN (?, ?) AND mode = 'paper' AND ts >= ?", keys + (since,))[0]
            vs[name] = {"n": n or 0, "settled": settled or 0, "wins": wins or 0, "pnl": pnl or 0.0, "paid": paid or 0.0,
                        "refused": refused or 0}
        out = {"since": since, "markets": markets, "vs": vs}
        self._smart_classic_cache = (now, out)
        return out

    def _smart_trades(self):
        """Its simulated trades of the last 24 hours, by market (kept 30 seconds: the page asks every few)."""
        hit = self.__dict__.get("_smart_trades_cache")
        now = time.time()
        if hit and now - hit[0] < 30:
            return hit[1]
        keys = tuple(lab.smart_for(m).key for m in (5, 15))
        out = {}
        for a, m, n, last, pnl, done in self.store._x(
                "SELECT asset, minutes, COUNT(*), MAX(ts), SUM(COALESCE(pnl, 0)), SUM(pnl IS NOT NULL) FROM bets WHERE variant IN (?, ?)"
                " AND mode = 'paper' AND status = 'filled' AND ts >= ? GROUP BY asset, minutes", keys + (now - 86400,)):
            out[f"{a}|{m}"] = {"n": n, "last": last, "pnl": pnl, "settled": done}
        self._smart_trades_cache = (now, out)
        return out

    def _smart_guarded(self):
        """What its guard held back from real money would have made, on real money's conditions (the "guarded"
        shadows), the last 7 days, by market (kept 30 seconds)."""
        hit = self.__dict__.get("_smart_guarded_cache")
        now = time.time()
        if hit and now - hit[0] < 30:
            return hit[1]
        keys = tuple(lab.smart_for(m).key for m in (5, 15))
        out = {}
        for a, m, n, f, st, w, pnl, paid in self.store._x(
                "SELECT asset, minutes, COUNT(*), SUM(status = 'filled'), SUM(status = 'filled' AND pnl IS NOT NULL),"
                " SUM(status = 'filled' AND pnl > 0), COALESCE(SUM(CASE WHEN status = 'filled' THEN pnl END), 0),"
                " COALESCE(SUM(CASE WHEN status = 'filled' AND pnl IS NOT NULL THEN cost + fee END), 0)"
                " FROM bets WHERE variant IN (?, ?) AND mode = 'guarded' AND ts >= ? GROUP BY asset, minutes",
                keys + (now - 7 * 86400,)):
            out[f"{a}|{m}"] = {"rounds": n, "filled": f or 0, "settled": st or 0, "wins": w or 0, "pnl": pnl, "paid": paid}
        self._smart_guarded_cache = (now, out)
        return out

    EXIT_PROOF = 15  # exits settled (the last 7 days, the simulation's) before the shadow's verdict makes the exit real

    def _smart_exits(self):
        """The smart exit's shadow, the last 7 days, by market (kept 30 seconds): exits decided, how many the book took at
        real money's delay, and on the rounds settled what they'd have made against holding to the end."""
        hit = self.__dict__.get("_smart_exits_cache")
        now = time.time()
        if hit and now - hit[0] < 30:
            return hit[1]
        out = {}
        # (holding's result from the round's own winner: it stays measured once the exit is for real and the trade is "sold")
        held = ("CASE WHEN w.winner = e.side THEN e.shares - e.paid WHEN w.winner IN ('up', 'down') THEN -e.paid END")
        for a, m, n, done, settled, exit_pnl, held_pnl, saved, cut in self.store._x(
                "SELECT e.asset, e.minutes, COUNT(*), SUM(e.status = 'done'), SUM(e.status = 'done' AND w.winner IN ('up', 'down')),"
                " SUM(CASE WHEN e.status = 'done' AND w.winner IN ('up', 'down') THEN e.value - e.paid END),"
                f" SUM(CASE WHEN e.status = 'done' THEN {held} END),"
                f" SUM(e.status = 'done' AND {held} < 0), SUM(e.status = 'done' AND {held} > 0)"
                " FROM smart_exits e LEFT JOIN windows w ON w.asset = e.asset AND w.minutes = e.minutes AND w.window_start = e.window_start"
                " WHERE e.ts >= ? AND e.mode = 'paper' GROUP BY e.asset, e.minutes", (now - 7 * 86400,)):
            out[f"{a}|{m}"] = {"n": n, "done": done or 0, "settled": settled or 0, "exit_pnl": exit_pnl or 0.0,
                               "held_pnl": held_pnl or 0.0, "saved": saved or 0, "cut": cut or 0,
                               "active": (settled or 0) >= self.EXIT_PROOF and (exit_pnl or 0.0) > (held_pnl or 0.0)}
        self._smart_exits_cache = (now, out)
        return out

    SMART_WHY = {"nofit": "מתחברת לנתונים שלה (אחרי הפעלה מחדש)", "off": "ממתינה: בבדיקה על ימים שלא ראתה אין לה עכשיו יתרון כאן. בודקת שוב כל חצי שעה",
                 "time": "מחוץ לזמן הסבב", "done": "כבר נכנסה בסבב הזה", "nodata": "אין מחיר או ספר הזמנות",
                 "edge": "אין יתרון בקצה הזהיר (אחרי עמלה ומה שהכסף האמיתי משלם)", "floor": "היתרון רק מתחת לרצפת המחיר",
                 "closed": "היתרון רק בטווח שנסגר",
                 "dear": "מחיר יקר (80¢ ומעלה) בלי מרווח אמיתי, או בשניות האחרונות: שם המחיר זז מהר מההזמנה", "nofill": "הספר לא נתן מילוי במחיר שמשתלם",
                 "limits": "המגבלות (פתוחים / הפסד יומי) עצרו", "entered": "נכנסה",
                 "stale": "המחיר או הספר בני שנייה ויותר: על נתונים ישנים לא נכנסים",
                 "guard": "השומר או טווח סגור עצרו (כמו בכסף האמיתי); מה שהיה יוצא נשמר בצד"}

    def _smart_mood(self, S, markets, trades):
        """A few words on what החכמה is doing now, and the rest for the hover (the owner, 31.10.2026)."""
        now = time.time()
        running = getattr(self, "_smart_running", None)
        names = {"btc": "ביטקוין", "eth": "את'ריום", "sol": "סולנה", "xrp": "ריפל", "doge": "דוג'קוין", "bnb": "בינאנס", "hype": "הייפ"}
        label = {"proven": "פועלת · מוכחת", "trial": "פועלת · עוד לא מוכחת", "off": "פועלת ומחפשת · ממתינה"}
        lines = []
        for m in markets:
            T = trades.get(f"{m['asset']}|{m['minutes']}") or {}
            N = m.get("now") or {}
            best = N.get("best")
            near = "" if best is None else (f" · הכי קרוב בשעה האחרונה: {abs(best) * 100:.1f}¢ {'מעל' if best > 0 else 'חסר'}")
            stale = f" (נבדק לאחרונה לפני {N['age'] // 60} דק׳)" if (N.get("age") or 0) >= 120 else ""
            V = N.get("votes")
            if V:
                near += "\n   הוועדה: " + ", ".join(f"{name} {v:+.1f}" for name, v in V if abs(v) >= 0.05) if any(abs(v) >= 0.05 for _, v in V) else ""
            G = m.get("guarded") or {}
            if G.get("settled"):
                near += (f"\n   השומר עצר {G['rounds']} סבבים ב-7 ימים; אילו נכנסו: {G['wins']} מתוך {G['settled']} ניצחו,"
                         f" {'+' if G['pnl'] >= 0 else '-'}${abs(G['pnl']):.2f}")
            lines.append(f"{names.get(m['asset'], m['asset'].upper())} {m['minutes']} דק׳: {label.get(m['state'], m['state'])}"
                         f"{' · ' + str(T['n']) + ' טריידים ב-24 שעות' if T.get('n') else ''}"
                         f"\n   {self.SMART_WHY.get(N.get('why'), m.get('why') or '')}{stale}{near}")
        n24 = sum(t["n"] for t in trades.values())
        pnl = sum(t["pnl"] or 0 for t in trades.values())
        last = max((t["last"] or 0 for t in trades.values()), default=0)
        states = {m["state"] for m in markets}
        if S.get("error"):
            tone, text = "bad", "עושה בעיות"
        elif not S.get("ts"):
            tone, text = "busy", "מכיילת בפעם הראשונה" if running else "מחכה לבדיקה הראשונה"
        elif any(m.get("alarm") for m in markets):
            tone, text = "warn", "השומר עצר את הכסף האמיתי"
        elif last and now - last < 1800:
            settled = sum(t["settled"] or 0 for t in trades.values())
            tone, text = ("good", "סוחרת ומרוויחה") if settled and pnl > 0 else ("ok", "סוחרת") if not settled or pnl == 0 else ("warn", "סוחרת, בהפסד היום")
        elif states and states <= {"off"}:
            tone, text = "idle", "פועלת ומחפשת"
        else:
            tone, text = "ok", "פועלת ומחפשת"
        if running and S.get("ts"):
            text += " · מכיילת"
        head = [f"בדיקה אחרונה לפני {max(0, round((now - S['ts']) / 60))} דק׳ (כל {self.SMART_EVERY // 60} דק׳)" if S.get("ts") else "עוד לא נבדקה",
                f"ב-24 שעות: {n24} טריידים בסימולציה" + (f", {'+' if pnl >= 0 else '-'}${abs(pnl):.2f} על מה שנסגר" if n24 else "")]
        if S.get("error"):
            head.insert(0, "שגיאה בבדיקה: " + S["error"])
        if running:
            head.append("מכיילת עכשיו (בתהליך נפרד, כמה דקות)")
        return {"tone": tone, "text": text, "tip": "\n".join(head + [""] + lines)}

    CHAINS_EVERY = 1800

    REAL_GAP_EVERY = 3600

    ALIGN_KEEP = 60  # seconds the alignment's count is kept (a few indexed reads of the two modes' trades)

    def align_view(self, days=3.0, now=None):
        """The simulation against real money, round by round, over the last `days` (align.py), with what holds real
        money back right now beside it: its amount, its caps, whether it is trading, and what it skipped and why."""
        days = max(0.25, min(float(days), 60.0))
        now = now or time.time()
        cache = self.__dict__.setdefault("_align_cache", {})
        hit = cache.get(days)
        if hit and now - hit[0] < self.ALIGN_KEEP:
            return hit[1]
        out = align.study_db(self.cfg.db_path, now, days, self.strategy_names())
        L = self.live.status() if self.live else {}
        why = collections.Counter()
        for x in list(self.live.skips) if self.live else ():
            why[x["reason"]] += x.get("n", 1)
        try:
            (ln, lf), (sn, sf) = self._real_rates(now - 86400)
        except Exception:
            ln = lf = sn = sf = 0
        out["now"] = {"armed": bool(L.get("armed")), "stopped": (L.get("stopped") or {}).get("reason"),
                      "stake": L.get("stake"), "round_cap": self.live.round_cap() if self.live else None,
                      "daily_loss_limit": L.get("daily_loss_limit"), "today_exposure": L.get("today_exposure"),
                      "max_open": L.get("max_open"), "same_direction": L.get("same_direction"),
                      "fill_cap": self.fill_cap() if (self.fill_first_status() or {}).get("on") else None,
                      "sim_delay": self.real_delay(), "live_in_24h": [lf, ln], "sim_in_24h": [sf, sn],
                      "skips": [{"reason": r, "n": n} for r, n in why.most_common(8)],
                      "live_rules": sorted({(m["asset"], m["minutes"], m["variant"]) for m in self.live_main() if not m.get("paused")}),
                      "sim_rules": sorted({(m["asset"], m["minutes"], m["variant"]) for m in self.main_strategies() if not m.get("paused")})}
        cache[days] = (now, out)
        return out

    def _real_gap_tick(self, now=None):
        """What real money gets of what the lab measures (realgap.py), every hour: a few indexed reads."""
        now = now or time.time()
        if now - ((self.real_gap or {}).get("ts") or 0) < self.REAL_GAP_EVERY:
            return False
        try:
            self.real_gap = realgap.study_db(self.cfg.db_path, now)
            self.store.set_setting("real_gap_last", json.dumps(self.real_gap))
        except Exception as e:
            log.warning("Real-money gap: %s", e)
            self.real_gap = dict(self.real_gap or {}, ts=now, error=f"{type(e).__name__}: {e}"[:200])
        return True

    def _chains_tick(self, now=None, apart=True):
        now = now or time.time()
        if now - ((self.chains or {}).get("ts") or 0) < (600 if (self.chains or {}).get("error") else self.CHAINS_EVERY):
            return False
        live = [m for m in self.live_main() if not m.get("paused")]
        keys = {(m["asset"], m["minutes"], m["variant"]) for m in (live or self.main_strategies())}
        try:
            args = (self.cfg.db_path, now, keys)
            with getattr(self, "_heavy", None) or threading.Lock():
                out = chains.study_apart(*args) if apart else chains.study_db(*args)
            self.chains = out
            self.store.set_setting("chains_last", json.dumps(out))
            self.__dict__.pop("_hub_cache", None)
        except Exception as e:
            log.warning("Chains study: %s", e)
            self.chains = dict(self.chains or {}, ts=now, error=f"{type(e).__name__}: {e}"[:200])
        return True
    # The owner, 30.10.2026: the most real money a single round may hold, all strategies together, by the size
    # of the portfolio (cash and positions): up to $500 → $15, $500-750 → $30, from $750 → $50.
    ROUND_CAP_TIERS = ((500.0, 15.0), (750.0, 30.0), (None, 50.0))

    def portfolio(self):
        """What the real-money account holds now (cash and positions, as last read), or None before it was read."""
        w = self.live.wallet or {}
        if w.get("total") is not None:
            return float(w["total"])
        b = getattr(self.live, "_balance", None)
        return float(b[1]) if b else None

    def round_cap_system(self):
        total = self.portfolio()
        if total is None:
            return self.ROUND_CAP_TIERS[0][1]  # (not read yet: the smallest)
        for i, (upto, cap) in enumerate(self.ROUND_CAP_TIERS):
            if upto is None or (total <= upto if i == 0 else total < upto):
                return cap

    def _money_overrides(self):
        s = self._json_setting("money_override", {})
        return {m: {k: v for k, v in (s.get(m) or {}).items() if k in self.MONEY_KEYS and v is not None} for m in ("sim", "live")}

    def _owner_amounts_once(self):
        """The owner's choice of 26.10.2026, applied once: $5 a trade in both modes (the simulation as
        real money, so its numbers are the wallet's). Theirs to change afterwards, each mode on its own."""
        if self.store.get_setting("owner_amounts_20261026"):
            return
        self.store.set_setting("owner_amounts_20261026", "1")
        if not self.store._x("SELECT 1 FROM bets WHERE mode IN ('paper', 'live') LIMIT 1"):
            return  # (a new installation: its own defaults)
        over = self._money_overrides()
        for mode in ("sim", "live"):
            over[mode]["stake"] = 5.0
        self.store.set_setting("money_override", json.dumps(over))
        log.warning("Owner's amounts applied: $5 a trade (simulation and real money)")

    # The owner's choice of 26.10.2026: no layer of filters over the strategies (a price group, the most
    # a round may lose, a least chance, the model's agreement). Each strategy carries its own, tested in
    # the lab like the rest of it. What those filters left in the settings goes, once.
    OLD_FILTERS = ("price_band", "price_band_live", "price_band_proposal", "price_band_dismissed", "max_loss_sim",
                   "max_loss_live", "min_chance_sim", "min_chance_live", "model_agree", "brain_log")

    def _panels_once(self):
        """The expert panels of 27.10.2026, applied once: only proven strategies go into the
        simulation by themselves (no candidates), and no filter changes by itself on a strategy
        under test. Both the owner's to turn back on."""
        if self.store.get_setting("owner_panels_20261027"):
            return
        self.store.set_setting("owner_panels_20261027", "1")
        self.store.set_setting("lab_auto_candidates", "0")
        self.store.set_setting("rr_auto", json.dumps({"sim": False, "live": False}))
        log.warning("Panels' rules applied: no candidates into the simulation, no automatic filters")

    # The owner, 21.11.2026: "prepare the shortened version, 30-60, with real money, as a new strategy named Try B. Then I
    # turn Try A off and we run real money with Try B only. In the simulation we run both, and see which is better."
    # (Try A, 12 points in the last minute, lost with real money in its last thirty seconds: 20 trades, 3 won.) Once, and
    # only where Try A runs with real money (his server): Try B beside it there and in the simulation, whatever the number
    # of strategies on the market. Turning Try A off stays his.
    TRY_A, TRY_B = ("btc", 5, "twap|0.12|10-60"), ("btc", 5, "twap|0.12|30-60", "Try B")

    def _try_b_once(self):
        if self.store.get_setting("try_b_20261121"):
            return
        a, m, v, name = self.TRY_B
        if not any((x["asset"], int(x["minutes"]), x["variant"]) == self.TRY_A for x in self.live_main()):
            return
        self.store.set_setting("try_b_20261121", "1")
        if f"{a}|{m}|{v}" not in self.strategy_names():
            self.set_strategy_name(a, m, v, name)
        for mode in ("live", "sim"):
            main = self.strategies_for(mode)
            hit = [x for x in main if (x["asset"], int(x["minutes"]), x["variant"]) == (a, m, v)]
            for x in hit:
                x["paused"] = False
            if not hit:
                main.append({"asset": a, "minutes": m, "variant": v, "since": time.time()})
            self._set_removed(mode, (a, m, v), False)
            self._set_deleted((a, m, v), False)
            self._save_version(main, f"{name}: {a.upper()} {m}m: 12 נקודות ומעלה, בין 30 ל-60 שניות לסוף הסיבוב", "putback", mode=mode)
            self._save_for(mode, main, reset_readiness=False)
        log.warning("Try B (%s) is in the simulation and with real money, beside Try A", v)

    # The owner, 21.11.2026, his table of real orders full of refused ones that would have won: "still, we didn't get
    # into the trades. What do we do". His month: of 83 real orders the book refused, 62 (75%) were on the side that won:
    # the offers taken away while an order is on its way are the good ones. Paying more for them loses (a cent or two
    # more: -9% on the dollar; 2 to 6 cents: -29%). In 35 of the 83 the same price was on offer again when the refusal
    # came back, and where the rule's whole edge was still there (30) 70% won. So, a second try: Try C is Try B whose
    # refused order stays open 5 seconds and goes again at an offer still within the edge that stayed a second (the
    # research's entry "i"). Once, in the simulation only, where Try B runs there; real money is the owner's to connect.
    TRY_C = ("btc", 5, "twap|0.12|30-60|ei5", "Try C")

    def _try_c_once(self):
        if self.store.get_setting("try_c_20261121") or not self.store.get_setting("try_b_20261121"):
            return
        a, m, v, name = self.TRY_C
        main = self.strategies_for("sim")
        if not any((x["asset"], int(x["minutes"]), x["variant"]) == self.TRY_B[:3] for x in main):
            return
        self.store.set_setting("try_c_20261121", "1")
        if f"{a}|{m}|{v}" not in self.strategy_names():
            self.set_strategy_name(a, m, v, name)
        if any((x["asset"], int(x["minutes"]), x["variant"]) == (a, m, v) for x in main):
            return
        main.append({"asset": a, "minutes": m, "variant": v, "since": time.time()})
        self._set_removed("sim", (a, m, v), False)
        self._set_deleted((a, m, v), False)
        self._save_version(main, f"{name}: {a.upper()} {m}m: כמו Try B, והזמנה שנדחתה מנסה שוב עד 5 שניות", "putback", mode="sim")
        self._save_for("sim", main, reset_readiness=False)
        log.warning("Try C (%s) is in the simulation, beside Try B", v)

    # The panel of 22.11.2026 (the owner: "understand how to get into the good trades ... ideas that can be done"). Try B's
    # good month, the entries 30 to 60 seconds before the close, came from a rule whose window opened at 120 s: every one
    # of them was an edge that appeared in the last minute. Try B itself also buys, at its window's first second, an edge
    # that stood since before: the kind that lost (gate "n" above). Try D is Try B on new edges only. Once, in the
    # simulation only, beside Try B; real money is the owner's to connect.
    TRY_D = ("btc", 5, "twap|0.12|30-60|gn", "Try D")

    def _try_d_once(self):
        if self.store.get_setting("try_d_20261122") or not self.store.get_setting("try_b_20261121"):
            return
        a, m, v, name = self.TRY_D
        main = self.strategies_for("sim")
        if not any((x["asset"], int(x["minutes"]), x["variant"]) == self.TRY_B[:3] for x in main):
            return
        self.store.set_setting("try_d_20261122", "1")
        if f"{a}|{m}|{v}" not in self.strategy_names():
            self.set_strategy_name(a, m, v, name)
        if any((x["asset"], int(x["minutes"]), x["variant"]) == (a, m, v) for x in main):
            return
        main.append({"asset": a, "minutes": m, "variant": v, "since": time.time()})
        self._set_removed("sim", (a, m, v), False)
        self._set_deleted((a, m, v), False)
        self._save_version(main, f"{name}: {a.upper()} {m}m: כמו Try B, רק על יתרון חדש (לא על יתרון שכבר עמד כשהחלון נפתח)",
                           "putback", mode="sim")
        self._save_for("sim", main, reset_readiness=False)
        log.warning("Try D (%s) is in the simulation, beside Try B", v)

    # Try E (the owner, 23.11.2026: "approved, build Try E in the simulation and the exit's shadow"): Try A with the two
    # changes the study of its $10 losses left standing, in the simulation only, beside Try A as it is, to be compared
    # after a week. No entry when our chance for the side is under 20% (0 wins in 33 rounds wherever it was looked
    # for), and on the underdog only a new edge (gate "nu"). On the simulation's 133 Try A trades the two together took
    # the losses of $9 or more from 53 to 29 and lost 2 of 48 wins; the lab's earlier month disagreed about the second.
    TRY_E = ("btc", 5, "twap|0.12|10-60|c20|gnu", "Try E")

    def _try_e_once(self):
        if not self.store.get_setting("exit_shadow_since"):
            self.store.set_setting("exit_shadow_since", str(time.time()))
        if self.store.get_setting("try_e_20261123"):
            return
        a, m, v, name = self.TRY_E
        main = self.strategies_for("sim")
        if not any((x["asset"], int(x["minutes"]), x["variant"]) == self.TRY_A for x in main):
            return  # (beside Try A, where the simulation runs it: nowhere else)
        self.store.set_setting("try_e_20261123", "1")
        if f"{a}|{m}|{v}" not in self.strategy_names():
            self.set_strategy_name(a, m, v, name)
        if any((x["asset"], int(x["minutes"]), x["variant"]) == (a, m, v) for x in main):
            return
        main.append({"asset": a, "minutes": m, "variant": v, "since": time.time()})
        self._set_removed("sim", (a, m, v), False)
        self._set_deleted((a, m, v), False)
        self._save_version(main, f"{name}: {a.upper()} {m}m: כמו Try A, בלי כניסה כשהסיכוי שלנו מתחת ל-20%, ועל הצד החלש רק על יתרון חדש",
                           "putback", mode="sim")
        self._save_for("sim", main, reset_readiness=False)
        log.warning("Try E (%s) is in the simulation, beside Try A", v)

    # "המנצחת B" on Ethereum, in the simulation only (the owner, 24.11.2026: "we're stuck in circles; many don't get in
    # and one loss wipes most of the wins"; a month of real money on Bitcoin's 5 minutes: 259 fills at +1.8% on the
    # money, 253 orders refused of which 64% would have won, and a cent or three more would have filled none of them).
    # The lab's Ethereum 5 minutes refused 24% of its orders against Bitcoin's 40%, and made +8.6% (90% between +2.6%
    # and +15.5%, 854 fills): a market where fewer of the good orders are taken away, perhaps. The lab's fills only: so
    # the same rule goes into the simulation there, beside the Bitcoin one, to be seen on the simulation's fills. Once,
    # and only where the simulation or real money runs it on Bitcoin.
    B_ETH = ("eth", 5, "twap|0.12|10-180|c70", "המנצחת B · את'ריום")

    def _b_eth_once(self):
        if self.store.get_setting("b_eth_20261124"):
            return
        a, m, v, name = self.B_ETH
        main = self.strategies_for("sim")
        runs = lambda rows: any((x["asset"], int(x["minutes"]), x["variant"]) == ("btc", 5, v) for x in rows)
        if not (runs(main) or runs(self.live_main())):
            return
        self.store.set_setting("b_eth_20261124", "1")
        if f"{a}|{m}|{v}" not in self.strategy_names():
            self.set_strategy_name(a, m, v, name)
        if any((x["asset"], int(x["minutes"]), x["variant"]) == (a, m, v) for x in main):
            return
        main.append({"asset": a, "minutes": m, "variant": v, "since": time.time()})
        self._set_removed("sim", (a, m, v), False)
        self._set_deleted((a, m, v), False)
        self._save_version(main, f"{name}: ETH 5m: אותו כלל של המנצחת B, על את'ריום, שם פחות הוראות נדחות (במעבדה 24% מול 40% בביטקוין)",
                           "putback", mode="sim")
        self._save_for("sim", main, reset_readiness=False)
        log.warning("The winner B (%s) is in the simulation on Ethereum's 5 minutes too", v)

    # The owner, 25.11.2026, real money switched off after a day that lost $92: "something happened: from earning and
    # winning, all the strategies began to lose, and in masses"; "do what is needed for the simulation to work". His export
    # of that morning, the rounds where real money sent an order of a rule the simulation ran too:
    #   16-21.11: 168 rounds, real money 72 fills -2.4%, the simulation 114 fills +52%: the 46 fills only the simulation
    #             got (real money's orders were refused there) made +$501, all of the difference;
    #   since 22.11: 167 rounds, real money 66 fills -13.6%, the simulation 82 fills -14.7%: the same.
    # From 04.11 to 21.11 13:04 UTC (1.388) the tuning of the simulation's delay counted none of real money's refusals
    # and kept the simulation and the lab at their shortest delay, 0.75 s: they got in where a real order is refused, and
    # those are the winners. Nothing broke on 22.11: the simulation began telling the truth, and every figure from before
    # is of orders real money never gets. So the figures count from HONEST_SINCE, the first whole day after: the lab's
    # verdicts (only trades from then on prove anything), the lab's and the simulation's pages, and each simulation
    # card. Nothing is deleted, and the owner's own later resets stand.
    # And while real money is off the two proof tests, the only thing with a profit in real money (a bid that rests in
    # the book instead of an order that takes from it and is refused when it would have won), have nowhere to run: their
    # two rules go into the simulation (SIM_RESTING), where a resting bid is filled only when sellers go through its
    # price, the careful end. Once, and only where the rule they rest the bid of runs in the simulation.
    HONEST_SINCE = 1795305600.0  # 22.11.2026 00:00 UTC
    SIM_RESTING = (("btc", 5, "twap|0.12|10-120", "twap|0.12|10-120|es1", "המנצחת A · הצעה ממתינה"),
                   ("btc", 5, "twap|0.12|10-180|c70", "twap|0.12|10-180|c70|es1", "המנצחת B · הצעה ממתינה"))

    def _honest_once(self):
        if self.store.get_setting("honest_20261125"):
            return
        self.store.set_setting("honest_20261125", "1")
        H = self.HONEST_SINCE
        if not (self.real_fills_since and self.real_fills_since < H):
            return  # (a system that began after it: nothing from before to set aside)
        self.real_fills_since = H
        self.store.set_setting("lab_real_fills_since", str(H))
        self.store.set_setting("real_conditions_since", str(max(self.cond_since(), H)))
        since = self.count_since()
        for area in ("sim", "lab"):
            since[area] = max(float(since.get(area) or 0), H)
        self.store.set_setting("count_since", json.dumps(since))
        main = self.strategies_for("sim")
        cards = self.card_since()
        for x in main:
            k = _key(x["asset"], int(x["minutes"]), x["variant"])
            cards.setdefault("paper", {})[k] = max(float(cards.get("paper", {}).get(k) or 0), H)
        self.store.set_setting("card_since", json.dumps(cards))
        self.__dict__.pop("_twin_cache", None)
        added = []
        for a, m, of, v, name in self.SIM_RESTING:
            on = lambda key: any((x["asset"], int(x["minutes"]), x["variant"]) == (a, m, key) for x in main)
            if not on(of) or on(v):
                continue
            if f"{a}|{m}|{v}" not in self.strategy_names():
                self.set_strategy_name(a, m, v, name)
            main.append({"asset": a, "minutes": m, "variant": v, "since": time.time()})
            self._set_removed("sim", (a, m, v), False)
            self._set_deleted((a, m, v), False)
            added.append(name)
        if added:
            self._save_version(main, "הצעה ממתינה בסימולציה: " + ", ".join(added) + " (אותו איתות, הצעה שמחכה בספר סנט מתחת למחיר)",
                               "putback", mode="sim")
            self._save_for("sim", main, reset_readiness=False)
        log.warning("The simulation's and the lab's figures count from 22.11.2026, when the simulation began getting in as "
                    "real money does; resting-bid rules into the simulation: %s", added or "none")

    def exit_shadow_view(self):
        """The exit's shadow on the taker rules (Tracker._exit_shadow), since it began (kept 30 seconds): by rule and by
        way of getting out, the exits decided, how many the book took at real money's delay, and on the rounds settled
        what they'd have made against holding to the end; beside each rule's own record over the same time."""
        hit = self.__dict__.get("_exit_shadow_cache")
        now = time.time()
        if hit and now - hit[0] < 30:
            return hit[1]
        try:
            since = float(self.store.get_setting("exit_shadow_since") or 0)
        except ValueError:
            since = 0.0
        names = self.strategy_names()
        held = ("CASE WHEN w.winner = e.side THEN e.shares - e.paid WHEN w.winner IN ('up', 'down') THEN -e.paid END")
        rows = []
        for a, m, v, way, n, done, settled, exit_pnl, held_pnl, saved, cut in self.store._x(
                "SELECT e.asset, e.minutes, e.variant, e.mode, COUNT(*), SUM(e.status = 'done'),"
                " SUM(e.status = 'done' AND w.winner IN ('up', 'down')),"
                " SUM(CASE WHEN e.status = 'done' AND w.winner IN ('up', 'down') THEN e.value - e.paid END),"
                f" SUM(CASE WHEN e.status = 'done' THEN {held} END),"
                f" SUM(e.status = 'done' AND {held} < 0), SUM(e.status = 'done' AND {held} > 0)"
                " FROM smart_exits e LEFT JOIN windows w ON w.asset = e.asset AND w.minutes = e.minutes AND w.window_start = e.window_start"
                " WHERE e.ts >= ? AND e.mode LIKE 'x:%' GROUP BY e.asset, e.minutes, e.variant, e.mode", (since,)):
            rows.append({"asset": a, "minutes": m, "variant": v, "name": names.get(f"{a}|{m}|{v}") or v, "way": way[2:], "n": n,
                         "done": done or 0, "settled": settled or 0, "exit_pnl": exit_pnl or 0.0, "held_pnl": held_pnl or 0.0,
                         "saved": saved or 0, "cut": cut or 0})
        base = []
        for v in EXIT_SHADOW:
            for a, m, n, lost, pnl in self.store._x(
                    "SELECT asset, minutes, COUNT(*), SUM(pnl < 0), SUM(pnl) FROM bets WHERE mode = 'paper' AND variant = ? AND status = 'filled'"
                    " AND pnl IS NOT NULL AND ts >= ? GROUP BY asset, minutes", (v, since)):
                base.append({"asset": a, "minutes": m, "variant": v, "name": names.get(f"{a}|{m}|{v}") or v, "n": n, "lost": lost or 0,
                             "pnl": pnl or 0.0})
        order = {w: i for i, w in enumerate(Tracker.XS_WAYS)}
        rows.sort(key=lambda r: (r["name"], order.get(r["way"], 9)))
        out = {"since": since, "rows": rows, "base": base}
        self._exit_shadow_cache = (now, out)
        return out

    def _filters_into_strategies_once(self):
        if self.store.get_setting("owner_no_filters_20261026"):
            return
        self.store.set_setting("owner_no_filters_20261026", "1")
        for k in self.OLD_FILTERS:
            self.store._x("DELETE FROM settings WHERE key = ?", (k,))
        self.store._x("DELETE FROM settings WHERE key LIKE 'brain\\_%' ESCAPE '\\'")
        log.warning("The filters over the strategies are gone: each strategy carries its own")

    def _migrate_money(self):
        """Before the strip, the amounts in the settings were the owner's: they stay the owner's."""
        if self.store.get_setting("money_override") is not None:
            return
        stored = self._json_setting("sim_limits", {})
        sim = {k: float(stored[k]) for k in ("stake", "daily_loss") if stored.get(k)}
        live = {}
        if self.store.get_setting("live_stake") is not None:
            live["stake"] = float(self.store.get_setting("live_stake"))
        if self.store.get_setting("live_daily_loss_limit") is not None:
            live["daily_loss"] = float(self.store.get_setting("live_daily_loss_limit"))
        self.store.set_setting("money_override", json.dumps({"sim": sim, "live": live}))

    def money_system(self, mode):
        """The system's values: the stake that made the most money on the strategies running there
        (or the default until there is enough data); a day's limit of two full losing rounds of
        everything connected; one entry per trade."""
        live = mode == "live"
        best = (getattr(self, "stake_curve", {}).get(mode) or {}).get("best")  # (none yet while starting up)
        stake = float(best) if best else (self.cfg.live_stake_usd if live else self.cfg.stake_usd)
        if live:
            stake = max(1.0, min(stake, self.cfg.live_max_stake_usd))
        running = max(1, sum(1 for m in self.strategies_for(mode) if not m.get("paused")))
        daily = float(max(10, round(stake * running * 2)))
        return {"stake": stake, "daily_loss": daily, "copies": 1, "rr": None,  # rr None: each strategy's own
                "round_cap": self.round_cap_system() if live else None}  # (the simulation: no cap a round)

    def money(self):
        out, over = {}, self._money_overrides()
        for mode in ("sim", "live"):
            sysv = self.money_system(mode)
            out[mode] = {k: {"value": over[mode].get(k, sysv[k]), "system": sysv[k], "override": k in over[mode]}
                         for k in self.MONEY_KEYS}
        # Today so far: realized losses plus everything still at stake (what the day's limit counts).
        day = period_starts(time.time(), self.cfg.timezone)["day"]
        out["sim"]["today"] = self.store._x(
            "SELECT COALESCE(SUM(CASE WHEN pnl IS NULL THEN cost + fee ELSE -pnl END), 0) FROM bets"
            " WHERE mode = 'paper' AND status = 'filled' AND ts >= ?", (day,))[0][0]
        out["live"]["today"] = self.live.today_exposure()
        out["live"]["portfolio"] = self.portfolio()
        out["live"]["round_cap_tiers"] = [list(x) for x in self.ROUND_CAP_TIERS]
        return out

    def set_money(self, mode, values, reset=False):
        """The owner's values (a key set to None goes back to the system's); reset: all of them."""
        mode = "live" if mode == "live" else "sim"
        allm = self._money_overrides()
        mine = {} if reset else dict(allm[mode])
        for k, v in (values or {}).items():
            if k not in self.MONEY_KEYS:
                continue
            if v is None or v == "":
                mine.pop(k, None)
                continue
            v = float(v)
            if k == "stake" and not 1 <= v <= (self.cfg.live_max_stake_usd if mode == "live" else 10_000):
                raise ValueError("סכום לטרייד מחוץ לטווח")
            if k == "daily_loss" and not (v == 0 and mode == "sim") and not 1 <= v <= 100_000:
                raise ValueError("הפסד יומי מחוץ לטווח")
            if k == "copies" and not 1 <= v <= 10:
                raise ValueError("כניסות לכל טרייד: בין 1 ל-10")
            if k == "rr" and not 0 <= v <= 3:
                raise ValueError("יחס סיכוי / סיכון: בין $0 ל-$30 על כל $10")
            if k == "round_cap" and (mode != "live" or not (v == 0 or 1 <= v <= 100_000)):
                raise ValueError("תקרה לסבב: $0 (בלי תקרה) או בין $1 ל-$100,000, ורק בכסף אמיתי")
            mine[k] = int(v) if k == "copies" else v
        allm[mode] = mine
        self.store.set_setting("money_override", json.dumps(allm))
        self._apply_money()
        log.warning("Money (%s): %s", mode, "the system's values" if not mine else mine)

    def _apply_money(self):
        M = self.money()
        sim, live = M["sim"], M["live"]
        limits = self.sim_limits()
        limits["stake"] = float(sim["stake"]["value"])
        limits["daily_loss"] = float(sim["daily_loss"]["value"]) if sim["daily_loss"]["value"] else None
        self.store.set_setting("sim_limits", json.dumps(limits))
        self.store.set_setting("live_stake", float(live["stake"]["value"]))
        if live["daily_loss"]["value"]:
            self.store.set_setting("live_daily_loss_limit", float(live["daily_loss"]["value"]))
        for t in self.trackers:
            t.sim_copies, t.live_copies = int(sim["copies"]["value"]), int(live["copies"]["value"])
        self._apply_main(self.main_strategies())  # the strip's risk/reward, if the owner set one
        self._apply_live_main(self.live_main())
        self._apply_sim()

    # Risk/reward research, per strategy (see rrlab.py): on every learning pass each connected
    # strategy is studied on its own trades; where the research proves a better filter, the
    # simulation takes it on its own (the owner can switch that off), real money only when the
    # owner applies it or switches its own automatic choice on. The owner can always set a
    # strategy's filter, or one for a whole mode on the money strip.
    def rr_auto(self):
        s = self._json_setting("rr_auto", {})
        # (off by default: a filter changed by itself while a rule is under test mixes its evidence)
        return {"sim": bool(s.get("sim", False)), "live": bool(s.get("live", False))}

    def set_rr_auto(self, mode, on):
        s = self.rr_auto()
        s["live" if mode == "live" else "sim"] = bool(on)
        self.store.set_setting("rr_auto", json.dumps(s))
        self._apply_rr_research()

    def _study_rr(self, db):
        out = {}
        for mode in ("sim", "live"):
            entries = {(m["asset"], m["minutes"], m["variant"]): float(m.get("ratio") or 0.0) for m in self.strategies_for(mode)}
            out[mode] = rrlab.research(db, set(entries), entries)
        self.rr_research = out

    def _apply_rr_research(self):
        """The automatic part: a strategy whose research proves a better filter gets it, unless the
        owner set its filter or it changed fewer than rrlab.GAP trades ago."""
        auto, notes = self.rr_auto(), []
        for mode in ("sim", "live"):
            if not auto[mode] or self._money_overrides()[mode].get("rr") is not None:
                continue
            main, changed = self.strategies_for(mode), []
            for m in main:
                st = (getattr(self, "rr_research", {}).get(mode) or {}).get((m["asset"], m["minutes"], m["variant"]))
                if not st or st["verdict"] != "change" or m.get("ratio_src") == "owner":
                    continue
                if m.get("ratio_n") is not None and st["n"] - m["ratio_n"] < rrlab.GAP:
                    continue
                before = float(m.get("ratio") or 0.0)
                m.update(ratio=st["recommended"], ratio_src="system", ratio_n=st["n"], ratio_ts=time.time())
                tb, tn = st["test_best"], st["test_now"]
                why = (f"נבחר על {st['train_n']} הטריידים הישנים; על {st['test_n']} החדשים: "
                       f"{(tb['roi'] or 0) * 100:+.1f}% מול {(tn['roi'] or 0) * 100:+.1f}% בלי השינוי")
                changed.append(m)
                notes.append({"mode": mode, "asset": m["asset"], "minutes": m["minutes"], "rule": lab.describe(m["variant"]),
                              "before": before, "after": st["recommended"], "why": why})
            if changed:
                self._save_version(main, "יחס סיכוי / סיכון: " + "; ".join(f"{c['asset'].upper()} {c['minutes']}m" for c in changed),
                                   "ratio", mode=mode)
                self._save_for(mode, main, reset_readiness=False)
        if notes and getattr(self, "notifier", None):
            self.notifier.rr_changed(notes)
            log.warning("Risk/reward research changed %d filters", len(notes))

    def set_strategy_ratio(self, mode, asset, minutes, variant, ratio):
        """The owner's filter for one strategy where it runs (None: back to the research's choice)."""
        mode = "live" if mode == "live" else "sim"
        main = self.strategies_for(mode)
        hit = [m for m in main if (m["asset"], m["minutes"], m["variant"]) == (asset, int(minutes), variant)]
        if not hit:
            raise ValueError("האסטרטגיה הזאת לא מחוברת שם")
        st = (getattr(self, "rr_research", {}).get(mode) or {}).get((asset, int(minutes), variant)) or {}
        for m in hit:
            if ratio is None:
                m.update(ratio=st.get("recommended") or 0.0, ratio_src="system", ratio_n=st.get("n"), ratio_ts=time.time())
            else:
                if not 0 <= float(ratio) <= 3:
                    raise ValueError("יחס סיכוי / סיכון: בין $0 ל-$30 על כל $10")
                m.update(ratio=float(ratio), ratio_src="owner", ratio_ts=time.time())
        self._save_version(main, f"יחס סיכוי / סיכון ({'המערכת' if ratio is None else 'שלך'}): {asset.upper()} {minutes}m",
                           "ratio", mode=mode)
        self._save_for(mode, main, reset_readiness=False)

    # The amount a round, per strategy (see stakes.py): each connected strategy's settled lab trades
    # replayed at each amount against the order book they met; the amount with the most profit
    # (and enough trades) is the system's choice, taken on its own. The mode's amount on the money
    # strip is the ceiling for the system's choice (in real money the owner's amount is the most the
    # system may put on a trade); an amount the owner sets on a strategy is used as set.
    STAKE_GAP = 30  # new trades of a strategy between two changes of its amount

    def _study_stakes(self, db):
        out = {}
        for mode in ("sim", "live"):
            out[mode] = {}
            for m in self.strategies_for(mode):
                key = (m["asset"], m["minutes"], m["variant"])
                if key not in out[mode]:
                    out[mode][key] = stakes.curve(db, self.cfg, {key})
        self.stake_research = out

    # One amount for every trade (the owner's rule, on by default): every strategy trades the mode's
    # amount, not one of its own (the research's or one set for it), so a loss is always the same and
    # a win, inside the price group, always in the same range.
    def uniform_stake(self, mode="sim"):
        return self.store.get_setting(f"uniform_stake_{'live' if mode == 'live' else 'sim'}", "1") == "1"

    def set_uniform_stake(self, mode, on):
        self.store.set_setting(f"uniform_stake_{'live' if mode == 'live' else 'sim'}", "1" if on else "0")
        self._apply_main(self.main_strategies())
        self._apply_live_main(self.live_main())

    def _strategy_stake(self, mode, m):
        """The amount a round this strategy trades where it runs (0: the mode's amount)."""
        if self.uniform_stake(mode):
            return 0.0
        stake = float(m.get("stake") or 0.0)
        if not stake or m.get("stake_src") == "owner":
            return stake
        # The mode's amount (the owner's on the money strip, or the system's). Not money(): this
        # runs while the engine starts, before what money() reads is there.
        over = self._money_overrides()[mode].get("stake")
        ceiling = float(over) if over is not None else float(self.money_system(mode)["stake"] or 0.0)
        return min(stake, ceiling) if ceiling else stake

    def _apply_stake_research(self):
        for mode in ("sim", "live"):
            main, changed = self.strategies_for(mode), []
            for m in main:
                st = (getattr(self, "stake_research", {}).get(mode) or {}).get((m["asset"], m["minutes"], m["variant"]))
                if not st or st["best"] is None or m.get("stake_src") == "owner":
                    continue
                if m.get("stake") and m.get("stake_n") is not None and st["trades"] - m["stake_n"] < self.STAKE_GAP:
                    continue
                if float(m.get("stake") or 0) == float(st["best"]):
                    continue
                m.update(stake=float(st["best"]), stake_src="system", stake_n=st["trades"], stake_ts=time.time())
                changed.append(m)
            if changed:
                self._save_version(main, "סכום לטרייד (המערכת): " + "; ".join(
                    f"{c['asset'].upper()} {c['minutes']}m ${c['stake']:g}" for c in changed), "stake", mode=mode)
                self._save_for(mode, main, reset_readiness=False)
                log.warning("Stake research (%s) set %d amounts", mode, len(changed))

    def set_strategy_stake(self, mode, asset, minutes, variant, stake):
        """The owner's amount a round for one strategy where it runs (None: back to the system's)."""
        mode = "live" if mode == "live" else "sim"
        main = self.strategies_for(mode)
        hit = [m for m in main if (m["asset"], m["minutes"], m["variant"]) == (asset, int(minutes), variant)]
        if not hit:
            raise ValueError("האסטרטגיה הזאת לא מחוברת שם")
        st = (getattr(self, "stake_research", {}).get(mode) or {}).get((asset, int(minutes), variant)) or {}
        for m in hit:
            if stake is None:
                m.update(stake=float(st.get("best") or 0.0), stake_src="system", stake_n=st.get("trades"), stake_ts=time.time())
            else:
                most = self.cfg.live_max_stake_usd if mode == "live" else 10_000
                if not 1 <= float(stake) <= most:
                    raise ValueError(f"סכום לטרייד: בין $1 ל-${most:g}")
                m.update(stake=float(stake), stake_src="owner", stake_ts=time.time())
        self._save_version(main, f"סכום לטרייד ({'המערכת' if stake is None else 'שלך'}): {asset.upper()} {minutes}m",
                           "stake", mode=mode)
        self._save_for(mode, main, reset_readiness=False)

    def stake_view(self):
        """For the page: each connected strategy's amount study and the amount in force, by mode and key."""
        R = getattr(self, "stake_research", {}) or {}
        out = {}
        for mode in ("sim", "live"):
            ceiling = float(self.money()[mode]["stake"]["value"] or 0.0)
            out[mode] = {}
            for m in self.strategies_for(mode):
                key = (m["asset"], m["minutes"], m["variant"])
                out[mode][_key(*key)] = {"study": (R.get(mode) or {}).get(key), "now": self._strategy_stake(mode, m) or ceiling,
                                         "src": m.get("stake_src") if m.get("stake") else None, "ceiling": ceiling}
        return out

    def rr_view(self):
        """For the page: each connected strategy's study, by mode and key."""
        R = getattr(self, "rr_research", {}) or {}
        return {mode: {_key(a, m, v): st for (a, m, v), st in (R.get(mode) or {}).items()} for mode in ("sim", "live")}

    # The protections a mode adds on top of the lab's rules, while "exactly like the lab" is off:
    # the mix with the market price, the caps on same-direction and open trades, a daily loss limit.
    def set_protections(self, mode, same_direction=None, max_open=None, daily_loss=None, blend=None):
        if mode == "live":
            if max_open is not None:
                self.live.set_max_open(max_open)
            if same_direction is not None:
                self.store.set_setting("live_same_direction", str(max(0, int(same_direction))))
        else:
            self.set_sim_limits(max_open=max_open, same_direction=same_direction)
        if daily_loss is not None:
            self.set_money(mode, {"daily_loss": daily_loss})
        if blend is not None:
            self.set_blend_use(mode, blend)

    def save_trading(self, mode, body):
        """A trading tab of the settings (simulation or real money), saved as one: what runs, the
        amount, and the protections."""
        stocks_variant = str(body["stocks_variant"]) if body.get("stocks_variant") else None
        if mode == "sim":
            self.set_sim_strategies(bool(body.get("crypto")), bool(body.get("stocks")), stocks_variant)
            if body.get("stake"):
                self.set_money("sim", {"stake": body["stake"]})
        else:
            if stocks_variant:
                self.push_stocks(stocks_variant)
            if body.get("stake"):
                self.set_money("live", {"stake": body["stake"]})
            self.live.set_strategy("crypto", bool(body.get("crypto")), confirmed=True)
            self.live.set_strategy("stocks", bool(body.get("stocks")), confirmed=True)
            # Real money mirrors the simulation: what goes live also runs there.
            on = self.sim_strategies()
            self.set_sim_strategies(on["crypto"] or bool(body.get("crypto")), on["stocks"] or bool(body.get("stocks")))
        P = body.get("protections")
        if P:
            self.set_protections(mode, same_direction=P.get("same_direction"), max_open=P.get("max_open"),
                                 daily_loss=P.get("daily_loss"), blend=P.get("blend"))

    # Operating costs: hosting is a fixed monthly figure the owner sets; Claude is measured.
    def operating_costs(self):
        return {"hosting": float(self._json_setting("operating_costs", {}).get("hosting", self.cfg.hosting_usd_month))}

    def set_operating_costs(self, hosting):
        hosting = float(hosting)
        if not 0 <= hosting <= 10000:
            raise ValueError("סכום לא תקין")
        self.store.set_setting("operating_costs", json.dumps({"hosting": hosting}))

    def costs_since(self, db, since, now):
        """Operating costs over a period: hosting pro rata (a 30-day month), Claude as spent."""
        hosting = self.operating_costs()["hosting"] * max(0.0, now - since) / (30 * 86400)
        claude = research.spent_since(db, since)
        return {"hosting": hosting, "claude": claude, "total": hosting + claude}

    def _save_main(self, main, reset_readiness=True):
        self.store.set_setting("main_strategies", json.dumps(main))
        # Readiness for real money is judged afresh on the new main strategy's own bets.
        if reset_readiness:
            self.store.set_setting("main_changed_at", str(time.time()))
        self._apply_main(main)
        log.warning("Main strategy is now: %s", ", ".join(f"{m['asset']}-{m['minutes']}m {m['variant']}" for m in main))
        self._refresh_lab_soon()

    # The lab's variants: the fixed grid plus what the search near winners added.
    def _owner_keys(self):
        """Every strategy connected to the owner (the simulation or real money, paused included)."""
        return {(m["asset"], m["minutes"], m["variant"]) for mode in ("sim", "live") for m in self.strategies_for(mode)}

    def _lab_variants(self, asset, minutes, every_time=False):
        """What the lab runs on a market: the fixed grid, what its search added, and every
        strategy connected to the owner there, so the lab keeps measuring what the owner runs.
        Only the entry times the owner picked (lab_times), if any: those strategies keep trading in
        the simulation and with real money, but the lab doesn't run them meanwhile."""
        mine = sorted(v for a, m, v in self._owner_keys() if (a, m) == (asset, minutes))
        if self.lab_closed():  # (the owner, 19.11.2026: only what runs for the owner, and the workshop's versions of it)
            return [lab.Variant.from_key(k) for k in dict.fromkeys(mine + self._refine_keys(asset, minutes))]
        if self.lab_focus():  # (the owner, 30.10.2026: the lab on the locked pair, and what runs for the owner)
            out = lab.both_for(minutes)
            # (and the makers, theirs and the maker check's zones, each twice: where the research found the edge,
            # the owner the same day: "we said being a market maker has an edge")
            grid = lab.variants_for(minutes)
            makers = [v for v in grid if lab.is_maker(v.key)]
            # (and every rule with a research card of its own: the end-of-round favourite, the owner's 70-80c rule)
            out += [v for v in grid if lab.family(v.key) == "end" or (v.price_hi and v.min_chance)]
            makers += [lab.Variant.from_key(k) for k in self._json_setting("lab_zones", [])
                       if lab.Variant.from_key(k).max_seconds_left <= minutes * 60 - 30]
            out += makers + [dataclasses.replace(v, fill="q") for v in makers if v.fill != "q"]
            keys = {v.key for v in out}
            # (and the workshop's versions of a strategy the owner sent there, and the research center's clones of
            # the running strategies: research, both)
            for k in dict.fromkeys(mine + self._refine_keys(asset, minutes) + self._bridge_keys(asset, minutes)):
                if k not in keys:
                    out.append(lab.Variant.from_key(k))
                    keys.add(k)
            return out
        extra = [k for k in self._json_setting("lab_dynamic", {}).get(_key(asset, minutes), [])
                 if not k.startswith("lotto")]  # (the lottery tickets left the lab)
        refining = self._refine_keys(asset, minutes)  # (the workshop's: always, whatever the entry times picked)
        refining += self._bridge_keys(asset, minutes)  # (and the research's clones, the same way)
        base = lab.variants_for(minutes)
        times = None if every_time else self.lab_times()
        if times is not None:  # (the owner's pick holds for every strategy in the lab, theirs too)
            base = [v for v in base if lab.time_group(v.key) in times]
            extra = [k for k in extra if lab.time_group(k) in times]
            mine = [k for k in mine if lab.time_group(k) in times]
        # The maker check's findings, as makers of their own (zones), on the markets long enough for them.
        zones = [k for k in self._json_setting("lab_zones", []) if lab.Variant.from_key(k).max_seconds_left <= minutes * 60 - 30]
        if times is not None:
            zones = [k for k in zones if lab.time_group(k) in times]
        base = base + [lab.Variant.from_key(k) for k in zones]
        keys = {v.key for v in base}
        out = base + [lab.Variant.from_key(k) for k in extra if k not in keys]
        keys |= set(extra)
        out += [lab.Variant.from_key(k) for k in mine if k not in keys]
        keys |= set(mine)
        out += [lab.Variant.from_key(k) for k in dict.fromkeys(refining) if k not in keys]
        keys |= set(refining)
        # Every maker twice: filled when sellers break through it, and by its place in the queue ("|q").
        twins = [dataclasses.replace(v, fill="q") for v in out if lab.is_maker(v.key) and v.fill != "q"]
        return out + [v for v in twins if v.key not in keys]

    # The crypto lab into real money (the owner, 30.10.2026): with the switch on, the lab's crypto strategies at stage
    # 2 and up (promising, candidate, proven; not the ones losing now) trade real money too, the moment they enter
    # (Tracker._mirror). One entry a round and side, or all of them: the owner's second switch.
    def lab_mirror(self):
        return {"on": self.store.get_setting("lab_mirror") == "1", "all": self.store.get_setting("lab_mirror_all") == "1"}

    def set_lab_mirror(self, on=None, all_=None, confirmed=False):
        if on is not None:
            if on and not confirmed:
                raise ValueError("צריך אישור כדי להפעיל")
            self.store.set_setting("lab_mirror", "1" if on else None)
            log.warning("Crypto lab -> real money: %s", "on" if on else "off")
        if all_ is not None:
            self.store.set_setting("lab_mirror_all", "1" if all_ else None)
        self._apply_mirror()

    MIRROR_STAGES = ("promising", "candidate", "proven")

    def mirror_keys(self):
        """The crypto lab's strategies at stage 2 and up now: {(asset, minutes, variant)}."""
        return {(b["asset"], b["minutes"], b["variant"]) for b in (self.lab or {}).get("board", [])
                if lab.family(b["variant"]) == "main" and b["status"] in self.MIRROR_STAGES
                and lab.entry_of(lab.Variant.from_key(b["variant"]))[0] != "s"}

    def _apply_mirror(self):
        M, keys = self.lab_mirror(), self.mirror_keys()
        for t in self.trackers:
            mine = {v for a, m, v in keys if (a, m) == (t.asset, t.minutes)}
            t.mirror = {"keys": mine, "all": M["all"]} if M["on"] and mine else None

    # The lab's focus (the owner, 30.10.2026: "erase everything unless it serves the research, and start over on
    # the trade that can't lose"): on, the lab runs the lock rules (hedge.py), the makers (where the research found
    # an edge), every rule with a research card of its own (the end-of-round favourite, the owner's 70-80c rule) and
    # the strategies the owner runs (their record goes on); the plain grid and its clones stop. Nothing is erased: their trades stay in the database, and
    # turning the focus off brings them all back where they were.
    def lab_focus(self):
        return self.store.get_setting("lab_focus", "both") == "both"

    # The experiments lab closed (the owner, 19.11.2026: "we settled on good strategies; the rest goes on in the more
    # advanced research"; the server was running out of memory every quarter of an hour, the lab's hundreds of
    # experimental rules and their millions of trades being most of its work). Closed, the lab runs only the strategies
    # connected to the owner (the simulation's and real money's: their record goes on, and what real money gets of it is
    # measured against it) and the workshop's versions of them; the grid, the lock rules, the makers, the end-of-round
    # rules, the clones and the search near winners stop. Nothing is erased, and opening it brings them all back.
    def lab_closed(self):
        return self.store.get_setting("lab_closed") == "1"

    def set_lab_closed(self, on):
        self.store.set_setting("lab_closed", "1" if on else "0")
        log.warning("The experiments lab: %s", "closed (only the owner's strategies)" if on else "open")
        if getattr(self, "current_variants", None) is not None:
            self._refresh_lab_variants()
        self._refresh_lab_soon()

    def close_lab(self):
        """Once: the lab closed (the owner's decision of 19.11.2026)."""
        if self.store.get_setting("lab_closed") is None:
            self.store.set_setting("lab_closed", "1")
            log.warning("The experiments lab is closed: only the owner's strategies and the workshop's versions run in it")
            return True
        return False

    def set_lab_focus(self, on):
        self.store.set_setting("lab_focus", "both" if on else "all")
        log.warning("Lab focus: %s", "the locked pair only" if on else "every rule")
        if getattr(self, "current_variants", None) is not None:
            self._refresh_lab_variants()
        self._refresh_lab_soon()

    # The entry times the lab runs on: the system's choice (all of them) unless the owner picked some.
    def lab_times(self):
        """The owner's entry times (a set of lab.TIME_GROUPS keys), or None: the system's (all)."""
        picked = self._json_setting("lab_times", None)
        groups = {g for g, _, _ in lab.TIME_GROUPS}
        picked = {g for g in picked or () if g in groups}
        return picked or None

    def set_lab_times(self, picked):
        """picked: the entry times to run on; None, empty or all of them: back to the system's choice."""
        groups = [g for g, _, _ in lab.TIME_GROUPS]
        picked = [g for g in groups if g in set(picked or ())]
        self.store.set_setting("lab_times", json.dumps(picked) if picked and len(picked) < len(groups) else None)
        log.warning("Lab entry times: %s", ", ".join(picked) if picked and len(picked) < len(groups) else "all (the system's)")
        if getattr(self, "current_variants", None) is not None:
            self._refresh_lab_variants()
        self._refresh_lab_soon()

    def lab_times_view(self):
        times, now = self.lab_times(), time.time()
        cached = getattr(self, "_times_count", None)
        if cached is None or now - cached[0] > self.MIX_GAP:  # (how many a time has, counted twice a minute)
            every = [v.key for t in self.trackers for v in self._lab_variants(t.asset, t.minutes, every_time=True)] if self.with_lab else []
            self._times_count = cached = (now, collections.Counter(lab.time_group(k) for k in every))
        return {"picked": sorted(times) if times else None,
                "groups": [{"key": g, "label": label, "on": times is None or g in times,
                            "variants": cached[1].get(g, 0)}
                           for g, label, _ in lab.TIME_GROUPS]}

    def _refresh_lab_variants(self):
        if not self.with_lab:
            return
        for t in self.trackers:
            t.set_variants(self._lab_variants(t.asset, t.minutes))
        self._refresh_variant_set()

    def _refresh_variant_set(self):
        self.current_variants = {(t.asset, t.minutes, v.key) for t in self.trackers for v in t.variants}
        dyn = self._json_setting("lab_dynamic", {})
        self.dynamic_variants = {(*k.split("|"), v) for k, vs in dyn.items() for v in vs}
        self.dynamic_variants = {(a, int(m), v) for a, m, v in self.dynamic_variants}

    def explore(self, board, now):
        """Search near winners: add neighbours of the leading variants, retire added ones that lose."""
        if not self.with_lab or self.lab_closed() or now - self._last_explore < self.cfg.explore_every_seconds:
            return
        self._last_explore = now
        dyn = self._json_setting("lab_dynamic", {})
        changed = False
        by_key = {(b["asset"], b["minutes"], b["variant"]): b for b in board}
        mine = self._owner_keys()
        for (asset, minutes, variant) in list(self.dynamic_variants):
            b = by_key.get((asset, minutes, variant))
            if b and b["status"] in ("losing", "failed") and (asset, minutes, variant) not in mine:  # never the owner's
                dyn[_key(asset, minutes)].remove(variant)
                retired = self._json_setting("lab_retired", [])
                self.store.set_setting("lab_retired", json.dumps(retired + [_key(asset, minutes, variant)]))
                changed = True
        total = sum(1 for vs in dyn.values() for k in vs if "|r" not in k)
        leaders = [b for b in board if b["status"] in ("proven", "candidate", "promising")
                   and b["bets"] >= self.cfg.lab_min_bets]
        leaders.sort(key=lambda b: -(b["roi_pessimistic"] if b["roi_pessimistic"] is not None else b["roi"]))
        for b in leaders:
            market = _key(b["asset"], b["minutes"])
            have = {v for (a, m, v) in self.current_variants if (a, m) == (b["asset"], b["minutes"])}
            times = self.lab_times()
            for near in lab.neighbours(b["variant"], b["minutes"]):
                if near in have or (times is not None and lab.time_group(near) not in times):
                    continue
                if total >= self.cfg.explore_total or len(dyn.get(market, [])) >= self.cfg.explore_per_market:
                    break
                dyn.setdefault(market, []).append(near)
                have.add(near)
                total += 1
                changed = True
        # Risk/reward versions ($3 / $5 / $7 for every $10) of the owner's strategies and the leaders,
        # on their own budget. One retired for losing isn't brought back.
        retired = set(self._json_setting("lab_retired", []))
        ratio_total = sum(1 for vs in dyn.values() for k in vs if "|r" in k)
        own = [(m["asset"], m["minutes"], m["variant"]) for mode in ("sim", "live") for m in self.strategies_for(mode)]
        tracked = {(t.asset, t.minutes) for t in self.trackers}
        for asset, minutes, variant in own + [(b["asset"], b["minutes"], b["variant"]) for b in leaders]:
            if (asset, minutes) not in tracked:
                continue
            market = _key(asset, minutes)
            have = {v for (a, m, v) in self.current_variants if (a, m) == (asset, minutes)} | set(dyn.get(market, []))
            for rv in lab.ratio_versions(variant):
                if rv in have or _key(asset, minutes, rv) in retired:
                    continue
                if ratio_total >= self.cfg.explore_ratio_total:
                    break
                dyn.setdefault(market, []).append(rv)
                ratio_total += 1
                changed = True
        if changed:
            self.store.set_setting("lab_dynamic", json.dumps(dyn))
            for t in self.trackers:
                t.set_variants(self._lab_variants(t.asset, t.minutes))
            self._refresh_variant_set()
            log.warning("Lab search: now %d added strategies near the leaders", total)

    # Analysis
    CALIB_EVERY = 6 * 3600  # seconds between two counts of the model's calibration on the running server
    ANALYSIS_EVERY = 1800  # ... and between two passes over the recorded seconds (the prediction's accuracy, the blend)

    def _calib_load(self, now):
        try:
            L = json.loads(self.store.get_setting("calib_last") or "null")
        except ValueError:
            L = None
        if L and now - (L.get("ts") or 0) < self.CALIB_EVERY and L.get("view") and L.get("calibration"):
            self.calibration, self._calib_view, self._calib_at = L["calibration"], L["view"], L["ts"]
            self._calib_counts = L.get("counts") or {}

    def refresh_analysis(self):
        """The slow numbers, every few minutes: prediction accuracy, what-if, calibration."""
        db = connect(self.cfg.db_path)
        try:
            markets = [(t.asset, t.minutes) for t in self.main_trackers]
            # (the two passes over every settled trade, the lab's millions among them: on the running server once in
            # CALIB_EVERY, not at every settling: 19.11.2026, they were most of a minute of the one processor, every
            # minute, and the model's correction moves by a hair in an hour)
            now = time.time()
            if self.streaming and self._calib_view is None:
                self._calib_load(now)  # (a restart doesn't count them again: the last count, when it is fresh enough)
            if not self.streaming or self._calib_view is None or now - self._calib_at >= self.CALIB_EVERY:
                self.calibration = calibration.calibrate(db, self.cfg)
                self._calib_view, self._calib_at = stats.calibration(db), now
                counts = dict(db.execute("SELECT mode, COUNT(*) FROM bets WHERE winner IS NOT NULL GROUP BY mode").fetchall())
                self._calib_counts = counts
                if self.streaming:
                    self.store.set_setting("calib_last", json.dumps({"ts": now, "calibration": self.calibration,
                                                                     "view": self._calib_view, "counts": counts}))
            # (the two passes over the recorded seconds, millions of them: half an hour apart on the running server, not at
            # every learning pass; 19.11.2026, the analysis took 17% of the one processor)
            if not self.streaming or self._analysis_core is None or now - self._analysis_at >= self.ANALYSIS_EVERY:
                self.market_blend = calibration.market_blend(db, self.cfg)
                self._analysis_core, self._analysis_at = stats.analysis(db, self.cfg, markets), now
            self.analysis = dict(self._analysis_core, calibration=self._calib_view, auto_calibration=self.calibration)
            self.stake_curve = {mode: stakes.curve(db, self.cfg, self._active_keys(mode)) for mode in ("sim", "live")}
            self._study_rr(db)
            self._study_stakes(db)
            # (the last round decided, from the rounds' own table; the count of settled trades with the hourly passes:
            # both walked every trade there is at every learning pass, 19.11.2026)
            last = db.execute("SELECT MAX(window_start + minutes * 60) FROM windows WHERE winner IS NOT NULL").fetchone()[0]
            self.learning["analysis"] = {"ts": time.time(), "settled": self._calib_counts, "last_resolved": last}
        finally:
            db.close()
        self._apply_rr_research()
        self._apply_stake_research()
        self._apply_money()
        for t in self.trackers:
            t.calib_k = self.calibration["k"]
            t.blend = (self.market_blend["a"], self.market_blend["b"]) if self.market_blend["applied"] else None
        self._apply_blend_use()
        self.store.prune_ticks(time.time() - self.tick_days() * 86400)

    def _lab_board(self, candidates):
        """lab.board_from: on the running server in a process of its own (it has the processor to
        itself there, and pages answer meanwhile); in tests, or if that process fails, right here."""
        args = (self.cfg.db_path, self.cfg, set(self.current_variants) if self.current_variants is not None else None,
                candidates, set(self.dynamic_variants), self.lab_since(), self.real_fills_since,
                period_starts(time.time(), self.cfg.timezone), self.cond_since())
        if self.streaming:
            try:
                if getattr(self, "_lab_proc", None) is None:
                    import concurrent.futures
                    import multiprocessing
                    # (behind the server: it yields the processor; a new one each pass: its memory goes back)
                    self._lab_proc = concurrent.futures.ProcessPoolExecutor(
                        1, mp_context=multiprocessing.get_context("spawn"), initializer=lab.behind, max_tasks_per_child=1)
                with getattr(self, "_heavy", None) or threading.Lock():  # (one heavy check at a time)
                    board = self._lab_proc.submit(lab.board_from, *args).result(timeout=600)
                self.lab_error = None
                return board
            except Exception as e:
                # (19.11.2026: it used to be counted here instead, in the server's own process: a pass too big for its
                # process then took the server's memory too, and the system killed the bot, every quarter of an hour.
                # Now the pass is skipped, the last table stays, and the page says so)
                self.lab_error = {"ts": time.time(), "error": f"{type(e).__name__}: {e}"[:200]}
                log.warning("lab board in its own process: %s; this pass skipped, the last table kept", e)
                proc, self._lab_proc = getattr(self, "_lab_proc", None), None
                if proc is not None:
                    proc.shutdown(wait=False, cancel_futures=True)
                    for p in list(getattr(proc, "_processes", None) or {}):  # (a pass still running is ended: its memory back)
                        try:
                            os.kill(p, 9)
                        except OSError:
                            pass
                return None
        return lab.board_from(*args)

    def refresh_lab(self):
        """Every few minutes: the lab ranking (with its stages and search) and the readiness checks."""
        now = time.time()
        candidates = {tuple(k.split("|", 2)): ts for k, ts in self._json_setting("lab_candidates", {}).items()}
        candidates = {(a, int(m), v): ts for (a, m, v), ts in candidates.items()}
        self._lab_at = now
        board = self._lab_board(candidates)
        if board is None:  # (the pass failed in its own process: the last table stays)
            return
        db = connect(self.cfg.db_path)
        try:
            fresh = [b for b in board["board"] if b["new_candidate"]]
            if fresh:
                stored = self._json_setting("lab_candidates", {})
                for b in fresh:
                    stored[_key(b["asset"], b["minutes"], b["variant"])] = now
                    b["candidate_since"], b["new_candidate"] = now, False
                self.store.set_setting("lab_candidates", json.dumps(stored))
                log.warning("Lab: %d strategies became candidates; they are now tested on new data", len(fresh))
            self.lab = board
            self._apply_mirror()  # (the strategies at stage 2 and up, again)
            self._set_good(board["board"])
            self.learning["lab"] = {"ts": time.time(), "rules": len(board["board"])}
            self._on_proven(board["board"])
            self._on_candidates(fresh)
            first = self.recording_since(db)
            last = db.execute("SELECT MAX(ts) FROM ticks").fetchone()[0]
            hours = (last - first) / 3600 if first and last else 0.0
            live_rules = {(m["asset"], m["minutes"], m["variant"]) for m in self.live_main() if not m.get("paused")}
            if live_rules == {(m["asset"], m["minutes"], m["variant"]) for m in self.main_strategies() if not m.get("paused")}:
                since = float(self.store.get_setting("main_changed_at", "0"))
                summary = stats.bet_summary(db, "paper", since=since, strategy="crypto")
            else:
                # Real money runs a rule the simulation doesn't: judged on that rule's own lab bets.
                since = float(self.store.get_setting("live_changed_at", "0"))
                summary = stats.bet_summary(db, "lab" if self.with_lab else "paper", since=since,
                                            strategy="crypto", keys=live_rules)
            readiness = stats.readiness(self.cfg, hours, stats.feed_agreement(db, self.cfg.resolution), summary)
            self.readiness = dict(readiness, computed_at=now, since=since)
            self.live.set_readiness(self.readiness["ready"])
            if self.stocks:
                stock_ready = self.stocks.readiness(db, now)
                self.live.set_strategy_readiness("stocks", bool(stock_ready and stock_ready["ready"]))
        finally:
            db.close()
        self.explore(board["board"], now)

    def _active_keys(self, mode):
        """The strategies running (not paused) in the simulation or with real money."""
        rules = self.live_main() if mode == "live" else self.main_strategies()
        return {(m["asset"], m["minutes"], m["variant"]) for m in rules if not m.get("paused")}

    def heart(self, now=None):
        """The heart of the system (the owner, 19.11.2026: "one place with all the data I keep photographing for you:
        the speed, the health, the falls, the counts and the connections; what is wrong with what isn't connected").
        Light: memory and counters only, no pass over the trades, so it answers on a busy server too."""
        now = now or time.time()
        H, st = self.health, self.store
        q = lambda xs, f: sorted(xs)[min(len(xs) - 1, int(f * len(xs)))] if xs else None
        lat = [s for ts, s in list(H.latency) if ts > now - 300]
        lag = [s for ts, s in list(H.loop_lag) if ts > now - 300]
        waits = [(ts, s, n) for ts, s, n in list(st.lock_waits) if ts > now - 300]
        loop_waits = [s for _, s, n in waits if n == "engine"]
        holds = sorted(((s, n, sql, ts) for ts, s, n, sql in list(st.lock_holds) if ts > now - 900), reverse=True)[:5]
        rates = dict(H.rates)
        fast = {src: dict(by) for src, by in list(H.fast_last.items())}

        def feed(key, name, stream, age=None, rate=None, note=None):
            return {"key": key, "name": name, "connected": bool(getattr(stream, "connected", False)) if stream is not None else None,
                    "age": age, "rate": rate, "error": getattr(stream, "last_error", None) if stream is not None else None,
                    "reconnects": getattr(stream, "reconnects", None) if stream is not None else None, "note": note,
                    "via": getattr(stream, "via", None), "on": stream is not None}
        ex = {x.name: x for x in self.exchanges}
        src_age = lambda s: now - max(fast[s].values()) if fast.get(s) else None
        late = self.books.late_view(now) if self.books else None
        feeds_ = [
            feed("chainlink", "מחירי Chainlink (דרך פולימרקט)", self.prices,
                 now - self.prices.last_price if self.prices and self.prices.last_price else None, rates.get("chainlink")),
            feed("books", "ספרי ההזמנות של פולימרקט", self.books,
                 max((t.snapshot.get("book_age") for t in self.main_trackers if (t.snapshot or {}).get("book_age") is not None),
                     default=None), rates.get("book")),
            feed("binance", "Binance ישיר", ex.get("binance"), src_age("binance"), rates.get("binance"),
                 None if ex.get("binance") else "לא מופעל"),
            feed("coinbase", "Coinbase ישיר", ex.get("coinbase"), src_age("coinbase"), rates.get("coinbase"),
                 None if ex.get("coinbase") else "לא מופעל"),
            {"key": "relay", "name": "Binance דרך פולימרקט (גיבוי)", "connected": bool(fast.get("relay")) and src_age("relay") < 30,
             "age": src_age("relay"), "rate": rates.get("relay"), "error": None, "reconnects": None, "note": None, "on": True},
            feed("binance_fut", "Binance חוזים (מדידה בלבד)", getattr(self, "lead_stream", None), None, rates.get("binance_fut")),
        ]
        # the order's way to Polymarket, measured on real orders
        T = st.read("SELECT decide, answer, status FROM order_timing WHERE ts >= ?", (now - 86400,))
        entry = {k: dict(zip(("sent", "filled"), st.read(
            "SELECT COUNT(*), COALESCE(SUM(status = 'filled'), 0) FROM bets WHERE mode = 'live' AND status IN ('filled', 'rejected')"
            " AND ts >= ?", (now - secs,))[0])) for k, secs in (("day", 86400), ("week", 7 * 86400))}
        L = self.live.status() if self.live else {}
        services = []

        def service(name, ok, text):
            services.append({"name": name, "ok": ok, "text": text})
        service("ארנק פולימרקט (הזמנות)", bool(L.get("configured")) and not L.get("stopped"),
                ("לא מחובר" if not L.get("configured") else "נעצר: " + str((L.get("stopped") or {}).get("reason")) if L.get("stopped")
                 else ("מסחר אמיתי דולק" if L.get("armed") else "מחובר, מסחר אמיתי כבוי"))
                + (f" · שגיאה אחרונה: {L['last_error']}" if L.get("last_error") else ""))
        try:
            A = self.atlas
            s_, acc = A.settings(), A.status.get("ibkr_acct")
            if s_.get("ibkr_on"):
                ok = bool(acc and now - acc.get("ts", 0) <= A.CONNECTED_WITHIN and not A.status.get("ibkr_error"))
                service("IBKR (אטלס)", ok, ("מחובר" if ok else "לא מחובר") + (f" · {A.status.get('ibkr_error')}" if A.status.get("ibkr_error") else ""))
            else:
                service("IBKR (אטלס)", None, "כבוי בהגדרות")
        except Exception as e:
            service("IBKR (אטלס)", None, f"לא ידוע: {type(e).__name__}")
        try:
            service("מייל", bool(self.notifier.configured()), "מוגדר" if self.notifier.configured() else "לא מוגדר")
        except Exception:
            pass
        P = getattr(self, "papertests", None)
        for key, name in (("mm", "מחקר: עושה שוק"), ("ladder", "מחקר: ביטקוין מול Deribit"), ("arb", "מחקר: ארביטראז'")):
            s_ = (getattr(P, "status", None) or {}).get(key) or {}
            last, err_at = s_.get("last"), s_.get("error_at") or 0
            bad = bool(s_.get("error")) and err_at > (last or 0)
            service(name, None if not last and not bad else not bad,
                    (f"שגיאה: {s_.get('error')}" if bad else "עוד לא רץ" if not last else f"רץ לפני {int((now - last) // 60)} דק׳"))
        lab_l = self.learning.get("lab") or {}
        service("דירוג המעבדה", None if not lab_l else not self.lab_error,
                ("סגורה · " if self.lab_closed() else "פתוחה · ")
                + (f"{lab_l.get('rules')} כללים, לפני {int((now - lab_l['ts']) // 60)} דק׳" if lab_l else "עוד לא דירגה")
                + (f" · הדירוג האחרון נכשל: {self.lab_error['error']}" if self.lab_error else ""))
        learned = self.learning.get("learned") or {}
        service("הלמידה", None if not learned else True,
                f"לפני {int((now - learned['ts']) // 60)} דק׳, לקחה {learned.get('took', 0):.0f} שניות" if learned else "עוד לא")
        service("הכיול של המודל", None if not self._calib_at else True,
                f"נספר לפני {int((now - self._calib_at) // 60)} דק׳ (פעם ב-{self.CALIB_EVERY // 3600} שעות)" if self._calib_at else "עוד לא")
        settle_l = self.learning.get("settle") or {}
        service("בדיקת הכרעות", None if not settle_l else now - settle_l["ts"] < 120,
                f"לפני {int(now - settle_l['ts'])} שניות" if settle_l else "עוד לא")
        # the guard
        try:
            g_hist = [t for t in json.loads(st.get_setting("watchdog_restarts") or "[]") if now - t < 6 * 3600]
        except (TypeError, ValueError):
            g_hist = []
        # what is wrong right now, in words
        problems = []
        for f in feeds_:
            if f["on"] and f["key"] != "binance_fut" and f["connected"] is False:
                problems.append(f"{f['name']} לא מחובר" + (f": {f['error']}" if f["error"] else ""))
            elif f["on"] and f["key"] in ("chainlink", "books", "coinbase", "binance") and f["age"] is not None and f["age"] > 5:
                problems.append(f"{f['name']}: המחיר האחרון בן {f['age']:.0f} שניות")
        mem = dict(H.memory(), trim=self.trimmed)
        if mem["machine"] and mem["now"] and mem["now"] > 0.8 * mem["machine"]:
            problems.append(f"הזיכרון כמעט מלא: {mem['now']:.0f}MB מתוך {mem['machine']:.0f}MB")
        if H.cpu.get("total") is not None and H.cpu["total"] > 0.85:
            problems.append(f"המעבד עמוס: {H.cpu['total'] * 100:.0f}% בדקה האחרונה")
        if q(lag, 0.95) is not None and q(lag, 0.95) > 0.2:
            problems.append(f"לולאת המסחר מתעכבת: {q(lag, 0.95) * 1000:.0f} אלפיות שנייה ב-95% מהמקרים")
        if loop_waits and max(loop_waits) > 0.5:
            problems.append(f"לולאת המסחר חיכתה למסד הנתונים עד {max(loop_waits):.1f} שניות")
        falls = [x for x in H.start_log if x["ts"] > now - 86400 and x["why"] in ("killed", "guard")]
        if falls:
            problems.append(f"{len(falls)} נפילות ב-24 שעות (האחרונה לפני {int((now - falls[-1]['ts']) // 60)} דק׳)")
        problems += [s_["name"] + ": " + s_["text"] for s_ in services if s_["ok"] is False]
        return {
            "now": now, "version": VERSION, "started_at": self.started_at, "uptime": now - self.started_at,

            "starts": H.start_log[-12:], "restarts_24h": sum(1 for x in H.start_log if x["ts"] > now - 86400) - 1,
            "restarts_24h_old": sum(1 for t in H.starts if t > now - 86400) - 1,
            "falls_24h": len(falls),
            "memory": mem, "cpu": H.cpu, "cpu_since_start": (lambda u: (u.ru_utime + u.ru_stime) / max(1.0, now - self.started_at))(
                __import__("resource").getrusage(__import__("resource").RUSAGE_SELF)),
            "db_mb": (lambda p: os.path.getsize(p) / 1e6 if os.path.exists(p) else None)(self.cfg.db_path),
            "disk": getattr(self, "disk", None) or {},
            "speed": {"reaction": {"p50": q(lat, 0.5), "p95": q(lat, 0.95), "max": max(lat, default=None), "per_second": len(lat) / 300},
                      "loop_lag": {"p50": q(lag, 0.5), "p95": q(lag, 0.95), "max": max(lag, default=None)},
                      "lock": {"loop_waits": len(loop_waits), "loop_max": max(loop_waits, default=None),
                               "loop_total": sum(loop_waits), "others_max": max((s for _, s, n in waits if n != "engine"), default=None),
                               "holds": [{"seconds": s, "thread": n, "sql": sql, "ts": ts} for s, n, sql, ts in holds]},
                      "gc": H.gc_view(now), "ticks_waiting": len(st._tick_buf), "stalls": H.stalls_view(now)},
            "orders": {"n": len(T), "filled": sum(1 for r in T if r[2] == "filled"),
                       "decide": q([r[0] for r in T], 0.5), "decide_p95": q([r[0] for r in T], 0.95),
                       "answer": q([r[1] for r in T], 0.5), "answer_p95": q([r[1] for r in T], 0.95), "entry": entry,
                       "legs": (lambda L_: {"n": len(L_), "post": q([x[1] for x in L_ if x[1] is not None], 0.5),
                                            "post_p95": q([x[1] for x in L_ if x[1] is not None], 0.95),
                                            "asked": sum(1 for x in L_ if x[2] is not None),
                                            "ask": q([x[2] for x in L_ if x[2] is not None], 0.5),
                                            # (of the order's own time: the requests to Polymarket themselves, and the
                                            # orders that took more than the one request)
                                            "http": q([x[4] for x in L_ if len(x) > 4 and x[4] is not None], 0.5),
                                            "http_p95": q([x[4] for x in L_ if len(x) > 4 and x[4] is not None], 0.95),
                                            "more": sum(1 for x in L_ if len(x) > 3 and (x[3] or 0) > 1)})(
                           [x for x in list(getattr(self.live, "order_legs", ())) if x[0] > now - 86400]),
                       "http": self.live.http_view(now) if self.live else []},
            "feeds": feeds_, "books_late": late, "book_match": (lambda day: {"checks": len(day), "within_1c": sum(1 for c in day if c["gap"] <= 0.011),
                                                         "max_gap": max((c["gap"] for c in day), default=None)})(
                [c for c in list(H.book_checks) if c["ts"] > now - 86400]),
            "clock_offset": H.clock_offset, "services": services,
            "guard": {"restarts_6h": len(g_hist), "max": 3, "held": len(g_hist) >= 3},
            "markets": len(self.trackers), "rules": sum(len(t.variants) for t in self.trackers),
            "storage": self.storage_view, "cleaning": self.cleaning_view(),
            "warnings": list(H.log.items)[-8:], "problems": problems,
        }

    def pulse(self, now=None):
        """The live, light view the dashboard asks for every second: how fresh the data is, how
        fast the system reacts, what it learned last, and each market's chance right now."""
        now = now or time.time()
        lat = [s for ts, s in list(self.health.latency) if ts > now - 60]
        ordered = sorted(lat)
        q = lambda f: ordered[min(len(ordered) - 1, int(f * len(ordered)))] if ordered else None
        snaps = [(t, t.snapshot or {}) for t in self.main_trackers]
        markets = [{"asset": t.asset, "minutes": t.minutes, "seconds_left": s.get("seconds_left"),
                    "fair_up": s.get("fair_up"), "up_ask": s.get("up_ask"), "down_ask": s.get("down_ask"),
                    "edge": s.get("edge"), "edge_side": s.get("edge_side"), "edge_need": s.get("edge_need"),
                    "depth_usd": s.get("depth_usd"), "price_age": s.get("price_age"), "book_age": s.get("book_age")}
                   for t, s in snaps]
        last_price = self.prices.last_price if self.prices else None
        return {"now": now,
                "price_age": now - last_price if last_price else None,
                "book_age": max((m["book_age"] for m in markets if m["book_age"] is not None), default=None),
                "reaction": {"p50": q(0.5), "p95": q(0.95), "per_second": len(lat) / 60},
                "learning": self.learning,
                "stake": {mode: {"best": c.get("best"), "reason": c.get("reason"), "trades": c.get("trades")}
                          for mode, c in self.stake_curve.items()},
                "markets": markets}

    def recording_since(self, db):
        """When the recording began. Kept as a setting, so it survives moving to another server
        (only the last day of the price recording travels with an export)."""
        stored = float(self.store.get_setting("recording_since") or 0) or None
        first = db.execute("SELECT MIN(ts) FROM ticks").fetchone()[0]
        since = min(x for x in (stored, first) if x) if (stored or first) else None
        if since and since != stored:
            self.store.set_setting("recording_since", str(since))
        return since

    def _daily(self):
        """Once a day, after research_hour_utc, ask Claude for the research summary."""
        if not research.configured():
            return
        now = time.gmtime()
        today = time.strftime("%Y-%m-%d", now)
        if now.tm_hour >= self.cfg.research_hour_utc and self.store.get_setting("research_day") != today:
            self.store.set_setting("research_day", today)
            self.run_research()

    def run_research(self):
        if self.research_running:
            raise ValueError("a summary is already being written")
        if not research.configured():
            raise ValueError("ANTHROPIC_API_KEY is not set on the server")
        self.research_running = True
        try:
            if self.lab is None:
                self.refresh_lab()
            db = connect(self.cfg.db_path)
            try:
                feed = {m: stats.feed_agreement(db, m) for m in ("twap", "point")}
            finally:
                db.close()
            hours = self.analysis["hours"] if self.analysis else (time.time() - self.started_at) / 3600
            research.run(self.store, self.lab, self.readiness, feed, hours)
        finally:
            self.research_running = False

    def start_research(self):
        """Kick off a summary in the background (from the dashboard button)."""
        if self.research_running:
            raise ValueError("a summary is already being written")
        if not research.configured():
            raise ValueError("ANTHROPIC_API_KEY is not set on the server")
        self.pool.submit(self._guard, "research", self.run_research)

    def _dashboard(self, db, starts):
        """Per period (day / week / month): trades and P&L, simulated and real, and the strategy mix."""
        out = {}
        for period, since in starts.items():
            trades = {}
            for mode in ("paper", "live"):
                s = stats.bet_summary(db, mode, since=since, strategy=self.strategy_filter())
                s.pop("rows")
                trades[mode] = s
            out[period] = {"since": since, "trades": trades, "costs": self.costs_since(db, since, time.time()),
                           "strategies": self._strategy_mix(db, period, since)}
        return {
            "periods": out,
            "strategies_total": sum(len(t.variants) for t in self.trackers) + 1,
            "thresholds": {"min_bets": self.cfg.dash_min_bets, "hot": self.cfg.dash_hot_roi,
                           "losing": self.cfg.dash_losing_roi},
            "timezone": self.cfg.timezone,
        }

    MIX_GAP = 30  # seconds between counts of the lab's strategies on the dashboard

    def _strategy_mix(self, db, period, since):
        """The lab's strategies by how they did. It reads every settled lab trade (seconds, with millions),
        so on the running server it is counted with the lab's table, in its process (lab.board_from): the
        page takes that count, a few minutes old at most; a period that just began (midnight) shows the
        last count until the next one. In tests (and before the first count), here, every MIX_GAP."""
        counted = ((self.lab or {}).get("mix") or {}).get(period)
        if counted and (counted[0] == since or self.streaming):
            return counted[1]
        if self.streaming:
            return dict(stats.strategy_mix_empty(), counting=True)  # (the first count after a start: a minute or so)
        hit = self._mix_cache.get(period)
        if hit is None or hit[0] != since or time.time() - hit[1] > self.MIX_GAP:
            hit = self._mix_cache[period] = (since, time.time(), stats.strategy_mix(db, self.cfg, since, self.current_variants))
        return hit[2]

    def _tickers(self):
        """The dashboard's strip: Bitcoin, Ether and Solana now, with their path through the current window."""
        out, seen = [], set()
        for t in sorted(self.trackers, key=lambda t: (t.asset not in self.cfg.assets, -t.minutes)):
            if t.asset not in self.cfg.assets or t.asset in seen or t.window is None:
                continue
            seen.add(t.asset)
            start, length = t.window, t.window_seconds
            path = [(ts, p) for ts, p in list(t.vol.samples) if start - 5 <= ts <= start + length]
            step = max(1, len(path) // 120)
            # Joined mid-window (a restart): no opening price yet, so the first price seen stands in.
            ref = t.open_price if t.open_price is not None else (path[0][1] if path else None)
            out.append({"asset": t.asset, "minutes": t.minutes, "window_start": start, "end": start + length,
                        "price": t.snapshot.get("price") or t.price, "open_price": ref,
                        "ref_is_open": t.open_price is not None,
                        "series": [(round(ts - start, 1), p) for ts, p in path[::step]]})
        return out

    def _stocks_main_state(self, db, now, board):
        if not self.stocks:
            return None
        main = self.stocks.main()
        out = {"main": dict(main, text=stocks.describe(main["variant"])) if main else None,
               "readiness": self.stocks.readiness(db, now),
               "recommendation": self.stocks.recommendation(board)}
        self._stocks_auto_push(board)
        if main:
            summary = stats.bet_summary(db, "paper", since=main["since"], strategy="stocks")
            summary.pop("rows")
            out["summary"] = summary
        return out

    def _positions(self, db, now):
        """Open paper and lab bets, grouped into one card per market window, with what
        Polymarket shows for it right now: both prices, the price to beat, the live
        price and its path through the window, and our entry."""
        rows = db.execute(
            "SELECT mode, variant, ts, asset, minutes, window_start, side, seconds_left, fair_prob, avg_price,"
            " shares, cost + fee AS paid, market FROM bets WHERE mode IN ('paper', 'lab', 'live', 'stocks')"
            " AND status = 'filled' AND pnl IS NULL AND ts > ? ORDER BY ts",
            (now - 24 * 3600,),
        ).fetchall()
        trackers = {(t.asset, t.minutes): t for t in self.trackers}
        book = self.books.get if self.books else (lambda token: None)
        cards = {}
        for r in rows:
            if r["minutes"] == 0:  # the stock markets: one card per market
                if not self.stocks or not r["market"]:
                    continue
                key = (r["mode"], r["market"])
                if key not in cards:
                    cards[key] = self.stocks.card(r["mode"], r["market"], r["asset"], r["window_start"], now, book)
                cards[key]["bets"].append({k: r[k] for k in ("variant", "ts", "side", "seconds_left", "fair_prob",
                                                             "avg_price", "shares", "paid")})
                continue
            key = (r["mode"], r["asset"], r["minutes"], r["window_start"])
            card = cards.get(key)
            if card is None:
                t = trackers.get((r["asset"], r["minutes"]))
                if t is None:
                    continue
                start, length = r["window_start"], r["minutes"] * 60
                card = {"mode": r["mode"], "asset": r["asset"], "minutes": r["minutes"], "window_start": start,
                        "end": start + length, "live": t.window == start, "bets": []}
                if card["live"]:
                    snap = t.snapshot
                    card.update({k: snap.get(k) for k in ("price", "open_price", "seconds_left", "fair_up",
                                                         "up_bid", "up_ask", "down_bid", "down_ask")})
                else:
                    w = db.execute("SELECT open_twap, close_twap, winner FROM windows"
                                   " WHERE asset = ? AND minutes = ? AND window_start = ?",
                                   (r["asset"], r["minutes"], start)).fetchone()
                    card.update({"open_price": w["open_twap"] if w else None,
                                 "price": w["close_twap"] if w else None, "seconds_left": 0})
                # The Chainlink path through the window, thinned to at most ~120 points. After
                # a restart the in-memory history is gone, so fall back to the stored ticks.
                path = [(ts, p) for ts, p in t.vol.samples if start - 5 <= ts <= start + length]
                if len(path) < 10:
                    path = [tuple(row) for row in db.execute(
                        "SELECT ts, price FROM ticks WHERE asset = ? AND minutes = ? AND window_start = ?"
                        " AND price IS NOT NULL ORDER BY ts", (r["asset"], r["minutes"], start))]
                step = max(1, len(path) // 120)
                card["series"] = [(round(ts - start, 1), p) for ts, p in path[::step]]
                if card.get("open_price") is None:
                    card.update(open_price=self._open_guess(t, start, path), open_estimated=True)
                cards[key] = card
            card["bets"].append({k: r[k] for k in ("variant", "ts", "side", "seconds_left", "fair_prob",
                                                   "avg_price", "shares", "paid")})
        out = {"paper": [], "lab": [], "live": [], "stocks": [], "rules": {}}
        for card in sorted(cards.values(), key=lambda c: (not c["live"], c["end"], c["asset"])):
            for b in card["bets"]:
                v = b["variant"] or "main"
                if card["mode"] == "lab" and "|" in v:
                    # (a rule's words once for the page, not with each of the lab's trades: dozens of lock rules a
                    # round made the page's every refresh a megabyte, 30.10.2026)
                    if v not in out["rules"]:
                        out["rules"][v] = lab.describe(v)
                    continue
                if v.startswith("stocks:"):
                    b["rule"] = stocks.describe(v.split(":", 1)[1])
                elif card["minutes"] == 0:
                    b["rule"] = stocks.describe(v) if "|" in v else v
                elif v != "main" and "|" in v:
                    b["rule"] = lab.describe(v)
                elif v == self.MANUAL:
                    b["rule"] = "הוספה ידנית שלך"
            out[card["mode"]].append(card)
        return out

    @staticmethod
    def _open_guess(t, start, path):
        """For a round whose opening average wasn't measured (the bot restarted in it), so its card
        still has a price to beat and a chart: Polymarket's own price to beat, else the average
        from the prices recorded before the restart, else the first price seen. Shown only, never
        traded on (the rules don't bet in such a round)."""
        guesses = t.open_guesses
        if start not in guesses:
            market = t.market if t.window == start else None
            guess = ((market or {}).get("price_to_beat") or t._recorded_twap(start - t.cfg.twap_seconds, start)
                     or (path[0][1] if path else None))
            if guess is None:
                return None
            if len(guesses) > 50:
                guesses.clear()
            guesses[start] = guess
        return guesses[start]

    def _alerts(self, now):
        """Problems the owner must see at a glance, in plain words, for the red banner."""
        alerts = []
        settled_in = now - self.started_at > 30  # streams need a few seconds after a start
        if self.streaming and self.prices and settled_in:
            last = self.prices.last_price
            if last is None or now - last > 30:
                alerts.append(f"מחירי Chainlink לא מגיעים כבר {int(now - (last or self.started_at))} שניות. "
                              "המערכת מתחברת מחדש לבד, ובינתיים לא מהמרת.")
        if self.streaming and self.books and settled_in:
            last = self.books.last_message
            if self.books.tokens and (last is None or now - last > 30):
                alerts.append(f"ספרי ההזמנות של פולימרקט לא מתעדכנים כבר {int(now - (last or self.started_at))} שניות. "
                              "המערכת מתחברת מחדש לבד, ובינתיים לא מהמרת.")
        if os.environ.get("RENDER") and not os.path.abspath(self.cfg.db_path).startswith("/data/"):
            alerts.append("הנתונים נשמרים בדיסק זמני ויימחקו בהפעלה הבאה של השרת. "
                          "ב-Render, POLYBOT_DB צריך להיות בתוך /data.")
        return alerts

    def import_data(self, f):
        """An export ZIP from another server replaces this one's data (see export.read)."""
        return export.read(self.cfg, f, replace=True)

    def export(self, out, full=False, light=False, progress=None, prices=False):
        """Everything recorded, as a ZIP for research (see export.py)."""
        return export.write(self.cfg, out, version=VERSION, full=full, light=light, progress=progress, prices=prices,
                            extra={"simulation_strategy": self.main_strategies(), "real_money_strategy": self.live_main()})

    def export_job(self):
        """The download made behind the page (export.Job)."""
        job = self.__dict__.get("_export_job")
        if job is None:
            folder = os.path.join(os.path.dirname(os.path.abspath(self.cfg.db_path)), "exports")
            job = self.__dict__.setdefault("_export_job", export.Job(folder, lambda path, kind, progress: export.in_process(
                self.cfg, path, kind, progress, version=VERSION,
                extra={"simulation_strategy": self.main_strategies(), "real_money_strategy": self.live_main()})))
        return job

    def export_start(self, kind):
        total = None
        if kind not in ("light", "prices"):  # (about how many rows: the bar's 100%)
            try:
                db = export.connect(self.cfg.db_path)
                try:
                    total = (db.execute("SELECT MAX(id) - MIN(id) + 1 FROM bets").fetchone()[0] or 0) + \
                        (db.execute("SELECT COUNT(*) FROM windows").fetchone()[0] or 0)
                finally:
                    db.close()
            except Exception:
                total = None
        return self.export_job().start(kind, total)

    # "Exactly like the lab": a strategy trades in the simulation (and, if the owner switches it on,
    # with real money) just as it did in the lab, so what the lab proved is what runs. No mix with
    # the market price, no risk/reward filter, no caps on open or same-direction trades and no
    # daily loss limit; only the stake is the owner's. On by default for the simulation, off by
    # default for real money, where those protections show in its tab with their values.
    def lab_exact(self):
        s = self._json_setting("lab_exact", {})
        out = {"sim": bool(s.get("sim", True)), "live": bool(s.get("live", False))}
        if self.live_mirror():  # (real money as the simulation: its switch is the simulation's)
            out["live"] = out["sim"]
        return out

    # Real money as the simulation (the owner, 29.10.2026: "the simulation makes money; real money should do
    # exactly what it does"): a strategy that runs in both trades with real money under the simulation's own
    # rules: its filter, "exactly like the lab", the mix with the market price. Only the owner's money stays
    # his own: the amount, the day's loss limit.
    def live_mirror(self):
        return self.store.get_setting("live_mirror", "1") == "1"

    def set_live_mirror(self, on):
        self.store.set_setting("live_mirror", "1" if on else "0")
        self.live.exact = self.lab_exact()["live"]
        self._apply_blend_use()
        self._apply_live_main(self.live_main())
        log.warning("Real money as the simulation: %s", "on" if on else "off")
        return {"live_mirror": self.live_mirror()}

    def set_lab_exact(self, mode, on):
        raw = self._json_setting("lab_exact", {})  # (the owner's own values: real money's kept while it mirrors)
        s = {"sim": bool(raw.get("sim", True)), "live": bool(raw.get("live", False))}
        s["live" if mode == "live" else "sim"] = bool(on)
        self.store.set_setting("lab_exact", json.dumps(s))
        s = self.lab_exact()
        self.live.exact = s["live"]
        self._apply_live_main(self.live_main())
        self._apply_blend_use()
        self._apply_sim()
        log.warning("Exactly like the lab: simulation %s, real money %s", s["sim"], s["live"])

    def protections(self):
        """What each mode adds on top of the lab's own rules, with its value now (shown in the
        trading tabs, so nothing is applied out of sight)."""
        limits, use = self.sim_limits(), self.blend_use()
        return {"sim": {"same_direction": limits["same_direction"], "max_open": limits["max_open"],
                        "daily_loss": limits["daily_loss"], "blend": use["sim"]},
                "live": {"same_direction": self.live.same_direction(), "max_open": self.live.max_open(),
                         "daily_loss": self.live.daily_loss_limit(), "blend": use["live"]},
                "blend_learned": bool(self.market_blend.get("applied")), "exact": self.lab_exact(), "live_mirror": self.live_mirror()}

    # Whether the learned mix with the market price drives the simulation's and real money's decisions.
    def blend_use(self):
        s = self._json_setting("blend_use", {})
        out = {"sim": bool(s.get("sim", True)), "live": bool(s.get("live", True))}
        if self.live_mirror():
            out["live"] = out["sim"]
        return out

    def set_blend_use(self, mode, on):
        s = self.blend_use()
        s["live" if mode == "live" else "sim"] = bool(on)
        self.store.set_setting("blend_use", json.dumps(s))
        self._apply_blend_use()

    def _apply_blend_use(self):
        use, exact = self.blend_use(), self.lab_exact()
        use = {m: use[m] and not exact[m] for m in use}  # the lab decides on our model alone
        for t in self.trackers:
            t.blend_sim, t.blend_live = use["sim"], use["live"]

    def _on_skip(self, tracker, rule, reason):
        key = (tracker.asset, tracker.minutes, tracker.window, rule.key, reason)
        if key in self._skip_seen:
            return  # once per window, rule and reason
        if len(self._skip_seen) > 50000:
            self._skip_seen.clear()
        self._skip_seen.add(key)
        now = time.time()
        self.skips.append((now, tracker.asset, tracker.minutes, rule.key, reason))
        # (and by day, kept over restarts by _quiet_tick: a week of why, for the strategies that never trade)
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        d = self._skip_days.setdefault(day, {}).setdefault(f"{tracker.asset}|{tracker.minutes}|{rule.key}", {})
        d[reason] = d.get(reason, 0) + 1

    # The strategies that never trade (the owner, 08.11.2026: "some haven't entered one trade in over a week: throw them
    # out, and find in the lab what was wrong with them"). Once a day, each of the simulation's strategies there for over
    # QUIET_DAYS without a single trade is taken out (to the "taken out" list: one click puts it back), with why: what the
    # lab did with the same rule on the same market that week, the orders the book refused, and what held it back.
    QUIET_DAYS = 7

    def _quiet_tick(self, now=None):
        now = now or time.time()
        keep = time.strftime("%Y-%m-%d", time.gmtime(now - 8 * 86400))
        self._skip_days = {d: v for d, v in self._skip_days.items() if d >= keep}
        self.store.set_setting("skip_days", json.dumps(self._skip_days))
        today = time.strftime("%Y-%m-%d", time.gmtime(now))
        if self.store.get_setting("quiet_cull_day") == today:
            return []
        self.store.set_setting("quiet_cull_day", today)
        return self.cull_quiet(now)

    def _quiet_why(self, db, key, now):
        """Why one strategy didn't trade in QUIET_DAYS: the lab's same rule on the same market, the simulation's orders the
        book refused, and what held it back (by reason). {"lab", "refused", "skips", "verdict"}."""
        a, m, v = key
        since = now - self.QUIET_DAYS * 86400
        n, wins, pnl = db.execute(
            "SELECT COUNT(*), COALESCE(SUM(pnl > 0), 0), COALESCE(SUM(pnl), 0) FROM bets WHERE mode = 'lab' AND status = 'filled'"
            " AND asset = ? AND minutes = ? AND variant = ? AND ts >= ?", (a, m, v, since)).fetchone()
        refused = db.execute("SELECT COUNT(*) FROM bets WHERE mode = 'paper' AND status = 'rejected' AND asset = ? AND minutes = ?"
                             " AND variant = ? AND ts >= ?", (a, m, v, since)).fetchone()[0]
        skips = {}
        for d in self._skip_days.values():
            for r, c in (d.get(f"{a}|{m}|{v}") or {}).items():
                skips[r] = skips.get(r, 0) + c
        in_lab = any((b.get("asset"), int(b.get("minutes") or 0), b.get("variant")) == key for b in (self.lab or {}).get("board", []))
        top = max(skips.items(), key=lambda kv: kv[1])[0] if skips else None
        if n == 0 and not refused and not skips:
            verdict = ("גם במעבדה: אף כניסה בשבוע על השוק הזה. התנאים של הכלל פשוט לא קרו: הכלל צר מדי לשוק הזה"
                       if in_lab else "המעבדה לא מריצה את הכלל הזה על השוק הזה, וגם בסימולציה התנאים שלו לא קרו כל השבוע")
        elif refused and refused >= max(skips.values(), default=0):
            verdict = f"היא ניסתה {refused} פעמים, אבל הספר דחה את ההזמנות (המחיר זז עד שההזמנה הגיעה)"
        elif top:
            what = {"gate": "השער שלה היה סגור", "limits": "הכללים מעל המעבדה עצרו אותה (פתוחים / אותו כיוון / הפסד יומי)",
                    "full": "הסכום של הסימולציה גדול ממה שהיה בספר (כל הסכום או כלום)", "refused": "הספר דחה את ההזמנות",
                    "late": "הסבב נגמר לפני שההזמנה הגיעה", "nodata": "לא היו נתוני מחיר בשבילה",
                    "stale": "המחיר או הספר היו בני שנייה ויותר",
                    "unsupported": "סוג שרץ רק במעבדה", "error": "תקלה בקוד שלה"}.get(top, top)
            verdict = f"{what} ({skips[top]} פעמים)"
        else:
            verdict = "התנאים של הכלל לא קרו בסימולציה"
        if n:
            verdict += f". במעבדה, באותו שבוע: {n} כניסות, {wins} ניצחו, {'+' if pnl >= 0 else '-'}${abs(pnl):.2f}"
        return {"lab": {"n": n, "wins": wins, "pnl": round(pnl, 2), "runs": in_lab}, "refused": refused, "skips": skips,
                "verdict": verdict}

    _archiving = False

    def _archive_tick(self, now=None):
        """The weekly cleaning (archive.py) when due: on Saturday, once a week; and once at the first chance after it came
        in (the database had grown too large to start: 09.11.2026), not before the bot is up ten minutes."""
        now = now or time.time()
        due, week = archive.due(self.store, now, self.cfg.timezone)
        first = not self.store.get_setting("archive_week") and now - self.started_at >= 600
        if not (due or first) or self._archiving:
            return None
        self._archiving = True
        try:
            with (getattr(self, "_heavy", None) or threading.Lock()):  # (one heavy job at a time)
                report = archive.run(self, now)
            self.store.set_setting("archive_week", week)
            return report
        finally:
            self._archiving = False

    # ---------- what the disk holds, and the cleaning by hand (the owner, 19.11.2026: "a serious cleaning procedure") ----------
    STORAGE_EVERY = 6 * 3600

    def storage(self, tables=True):
        """What takes the room: the disk, the database file and the room deleted rows left in it, each table's share
        (the database's own count, a pass over the whole file: `tables`), the trades a mode, and the files beside it."""
        d = self.store.disk()
        out = {"ts": time.time(), "disk": d, "tables": None, "modes": None, "files": []}
        folder = os.path.dirname(os.path.abspath(self.store.path))
        try:
            for name in sorted(os.listdir(folder)):
                path = os.path.join(folder, name)
                if os.path.isdir(path):
                    size = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(path) for f in fs
                               if os.path.exists(os.path.join(r, f)))
                    out["files"].append({"name": name + "/", "bytes": size})
                elif not name.startswith(os.path.basename(self.store.path)):
                    out["files"].append({"name": name, "bytes": os.path.getsize(path)})
            out["files"].sort(key=lambda f: -f["bytes"])
        except OSError:
            pass
        db = connect(self.cfg.db_path)
        try:
            # (from the index alone: the trades a mode)
            out["modes"] = {m: db.execute("SELECT COUNT(*) FROM bets WHERE mode = ?", (m,)).fetchone()[0]
                            for m in ("lab", "paper", "live", "stocks")}
            if tables:
                try:
                    rows = db.execute("SELECT name, SUM(pgsize) FROM dbstat GROUP BY name ORDER BY 2 DESC").fetchall()
                    owner = {r[0]: (r[1] if r[1] else r[0]) for r in db.execute(
                        "SELECT name, CASE WHEN type = 'index' THEN tbl_name END FROM sqlite_master")}
                    by = {}
                    for name, size in rows:  # (a table with its indexes)
                        by[owner.get(name, name)] = by.get(owner.get(name, name), 0) + (size or 0)
                    out["tables"] = sorted(([n, s] for n, s in by.items()), key=lambda x: -x[1])[:8]
                except Exception as e:  # (a database built without that count: the files and the trades still say most)
                    out["tables_error"] = f"{type(e).__name__}: {e}"[:120]
        finally:
            db.close()
        return out

    def _storage_tick(self, now=None):
        now = now or time.time()
        if not self.streaming or now - self.started_at < 900:
            return None
        if self.storage_view and now - (self.storage_view.get("ts") or 0) < self.STORAGE_EVERY:
            return None
        self.storage_view = self.storage()
        self.store.set_setting("storage_last", json.dumps(self.storage_view))
        return self.storage_view

    def clean_now(self, then_shrink=False):
        """The cleaning now, in the background (the heart's button): the same one Saturday runs. then_shrink (the owner,
        23.11.2026: "cleaning and then shrinking", one button): when it ends the file is made smaller as by shrink_now,
        or at the bot's next start when a real trade is open just then."""
        if self._archiving:
            raise ValueError("ניקוי כבר רץ")

        def go():
            self._archiving = True
            try:
                with (getattr(self, "_heavy", None) or threading.Lock()):
                    archive.run(self)
                self.storage_view = self.storage()
                self.store.set_setting("storage_last", json.dumps(self.storage_view))
            except Exception as e:
                log.warning("Cleaning by hand: %s", e)
            finally:
                self._archiving = False
            if then_shrink:
                try:
                    self.shrink_now()
                except ValueError as e:  # (a real trade open: asked for, and done on the way up next time)
                    if not self.store.get_setting("shrink_wanted"):
                        d = self.store.disk()
                        self.store.set_setting("shrink_wanted", json.dumps({"ts": time.time(), "reusable": d["reusable"], "db": d["db"]}))
                    log.warning("Shrinking after the cleaning waits for the next start: %s", e)
        threading.Thread(target=go, daemon=True, name="cleaning").start()
        return True

    def _shrink_again(self):
        """Once (1.380): the shrinking the cleaning of 19.11.2026 asked for was refused for room on the disk that the
        new way of shrinking doesn't need (Store.shrink): asked for again, for this start."""
        st = self.store
        if st.get_setting("shrink_again_1380") is not None:
            return
        st.set_setting("shrink_again_1380", "1")
        try:
            last = json.loads(st.get_setting("shrink_last") or "null") or {}
        except ValueError:
            last = {}
        if "אין מספיק מקום" in (last.get("skipped") or "") and not st.get_setting("shrink_wanted"):
            d = st.disk()
            st.set_setting("shrink_wanted", json.dumps({"ts": time.time(), "reusable": d["reusable"], "db": d["db"]}))

    def shrink_now(self):
        """The owner's button: the bot goes down in order and comes up again, making the database file smaller on its way
        up (Store.shrink): a few minutes without trading. Not with a real trade open."""
        if self._live_waiting():
            raise ValueError("יש טרייד פתוח בכסף אמיתי: אפשר אחרי שהוא יוכרע")
        if not self.store.get_setting("shrink_wanted"):
            d = self.store.disk()
            self.store.set_setting("shrink_wanted", json.dumps({"ts": time.time(), "reusable": d["reusable"], "db": d["db"]}))
        import signal
        log.warning("The database file is made smaller now: the bot goes down and comes up again")
        threading.Timer(1.0, lambda: os.kill(os.getpid(), signal.SIGTERM)).start()
        return True

    def cleaning_view(self):
        try:
            runs = json.loads(self.store.get_setting("archive_runs") or "[]")
        except ValueError:
            runs = []
        get = lambda k: self._json_setting(k, None)
        return {"running": self._archiving, "last": runs[-1] if runs else None, "shrink_wanted": get("shrink_wanted"),
                "shrink_last": get("shrink_last"), "lab_days": archive.LAB_DAYS_CLOSED if self.lab_closed() else archive.LAB_DAYS,
                "ticks_days": self.tick_days()}

    def archive_view(self):
        """The cleanings (the last ones) and the archive's files, for the settings."""
        try:
            runs = json.loads(self.store.get_setting("archive_runs") or "[]")
        except ValueError:
            runs = []
        return {"runs": runs[-8:][::-1], "files": archive.files(self.store.path)[:60], "lab_days": archive.LAB_DAYS,
                "ticks_days": self.tick_days(), "next_day": "שבת", "running": self._archiving}

    def cull_quiet(self, now=None):
        """The simulation's strategies with no trade in QUIET_DAYS (and there that long), taken out with why. Paused ones
        stay (a pause is the owner's own)."""
        now = now or time.time()
        since = now - self.QUIET_DAYS * 86400
        db = connect(self.cfg.db_path)
        try:
            traded = {(a, int(m), v) for a, m, v in db.execute(
                "SELECT DISTINCT asset, minutes, variant FROM bets WHERE mode = 'paper' AND status = 'filled' AND ts >= ?",
                (since,)).fetchall()}
            names, out = self.strategy_names(), []
            for x in list(self.strategies_for("sim")):
                key = (x["asset"], int(x["minutes"]), x["variant"])
                if x.get("paused") or key in traded or float(x.get("since") or 0) > since:
                    continue
                last = db.execute("SELECT MAX(ts) FROM bets WHERE mode = 'paper' AND status = 'filled' AND asset = ? AND minutes = ?"
                                  " AND variant = ?", key).fetchone()[0]
                why = self._quiet_why(db, key, now)
                self.remove_strategy(*key, mode="sim")
                out.append({"asset": key[0], "minutes": key[1], "variant": key[2], "name": names.get(f"{key[0]}|{key[1]}|{key[2]}"),
                            "ts": now, "last": last, "since": x.get("since"), **why})
        finally:
            db.close()
        if out:
            kept = json.loads(self.store.get_setting("quiet_removed") or "[]")
            self.store.set_setting("quiet_removed", json.dumps((kept + out)[-100:]))
            log.warning("Taken out for a week without a trade: %s", [(r["asset"], r["minutes"], r["variant"]) for r in out])
        return out

    def bets_csv(self, mode, days=14):
        """Every crypto trade of the simulation or real money in the last days, as a CSV (the owner, 31.10.2026: a
        download on the trades tables, all of them, not only the page's last rows); Excel reads it with its Hebrew."""
        import csv
        import io
        from datetime import datetime
        from zoneinfo import ZoneInfo
        db_mode = "live" if mode == "live" else "paper"
        tz, names, out = ZoneInfo(self.cfg.timezone), self.strategy_names(), io.StringIO()
        w = csv.writer(out)
        w.writerow(["time", "asset", "minutes", "round_start", "strategy", "variant", "side", "seconds_left", "our_chance",
                    "best_ask", "avg_price", "shares", "cost", "fee", "paid", "status", "error", "winner", "pnl", "seen"])
        for (ts, a, m, ws, v, side, left, prob, ask, avg, sh, cost, fee, status, err, winner, pnl, seen) in self.store._x(
                "SELECT ts, asset, minutes, window_start, variant, side, seconds_left, fair_prob, best_ask, avg_price, shares, cost,"
                " fee, status, error, winner, pnl, seen FROM bets WHERE mode = ? AND minutes > 0 AND ts >= ? ORDER BY ts",
                (db_mode, time.time() - days * 86400)):
            t = lambda x: datetime.fromtimestamp(x, tz).strftime("%Y-%m-%d %H:%M:%S") if x else ""
            r = lambda x, n=4: "" if x is None else round(x, n)
            w.writerow([t(ts), a, m, t(ws), names.get(f"{a}|{m}|{v}", ""), v, side, r(left, 1), r(prob), r(ask), r(avg), r(sh, 2),
                        r(cost), r(fee), r((cost or 0) + (fee or 0)), status, err or "", winner or "", r(pnl), r(seen)])
        return "\ufeff" + out.getvalue()

    def why_no_trades(self, db, now, hours=1.0):
        """The last hour of the simulation's main strategies: rounds that closed, trades made, and
        the times a rule had an edge but didn't bet, by reason."""
        since = now - hours * 3600
        markets = {(t.asset, t.minutes) for t in self.main_trackers}
        rounds = sum(1 for a, m, s in db.execute(
            "SELECT asset, minutes, window_start FROM windows WHERE window_start + minutes * 60 BETWEEN ? AND ?",
            (since, now)).fetchall() if (a, m) in markets)
        trades = db.execute("SELECT COUNT(*) FROM bets WHERE mode = 'paper' AND status = 'filled' AND minutes > 0 AND ts >= ?",
                            (since,)).fetchone()[0]
        reasons = {"full": 0, "limits": 0, "gate": 0, "refused": 0}
        by_rule = {}
        for ts, asset, minutes, rule, reason in list(self.skips):
            if ts >= since and reason in reasons:
                reasons[reason] += 1
            if ts >= now - 6 * 3600:
                r = by_rule.setdefault((asset, minutes, rule), {})
                r[reason] = r.get(reason, 0) + 1
        return {"hours": hours, "rounds": rounds, "rules": sum(len(t.main_rules) for t in self.main_trackers),
                "trades": trades, "skipped": reasons, "stake": self.sim_limits()["stake"],
                "sim_on": self.sim_strategies()["crypto"], "silent": self._silent(db, now, by_rule),
                "quiet_removed": self._quiet_removed_view()}

    def _quiet_removed_view(self):
        """The ones taken out for a quiet week, still out (one put back leaves the list), newest first."""
        here = {(x["asset"], int(x["minutes"]), x["variant"]) for x in self.strategies_for("sim")}
        rows = json.loads(self.store.get_setting("quiet_removed") or "[]")
        return [r for r in rows if (r["asset"], int(r["minutes"]), r["variant"]) not in here][-30:][::-1]

    def _silent(self, db, now, by_rule, quiet=86400):
        """The simulation's strategies without a trade for a day or more (the owner, 06.11.2026: "some haven't traded for
        a week: find out why"), each with when it last traded and what stopped it in the last hours."""
        last = {(a, m, v): ts for a, m, v, ts in db.execute(
            "SELECT asset, minutes, variant, MAX(ts) FROM bets WHERE mode = 'paper' AND status = 'filled' AND ts >= ?"
            " GROUP BY asset, minutes, variant", (now - 30 * 86400,)).fetchall()}
        names, out = self.strategy_names(), []
        for x in self.strategies_for("sim"):
            if x.get("paused"):
                continue
            k = (x["asset"], int(x["minutes"]), x["variant"])
            ts = last.get(k)
            if ts and now - ts < quiet:
                continue
            if now - float(x.get("since") or 0) < quiet:
                continue  # (new: give it its day)
            try:
                gate = getattr(lab.Variant.from_key(x["variant"]), "gate", "") or ""
            except (ValueError, IndexError):
                gate = ""
            # (החכמה's own last word, the classic's, and a market not followed: 07.11.2026, the audit)
            t = next((t for t in self.trackers if (t.asset, t.minutes) == k[:2]), None)
            word = None
            if t is None:
                word = "השוק הזה לא במעקב (ייכנס אחרי הפעלה מחדש של השרת)"
            elif k[2].startswith(lab.SMART + "|"):
                word = self.SMART_WHY.get((t.smart_diag or {}).get("why")) or (t.smart or {}).get("why")
            elif k[2].startswith(lab.SMART_CLASSIC + "|"):
                word = self.SMART_WHY.get((t.classic_diag or {}).get("why")) or (t.smart_classic or {}).get("why")
            out.append({"asset": k[0], "minutes": k[1], "variant": k[2], "name": names.get(f"{k[0]}|{k[1]}|{k[2]}"),
                        "last": ts, "gate": gate, "why": by_rule.get(k) or {}, "word": word})
        return sorted(out, key=lambda r: r["last"] or 0)[:40]

    def _trade_interval(self, db, now):
        """The average time between trades entered (the mode in use, the strategies that run),
        over the last 50 trades of the past week. None until there are a few."""
        ts = [r[0] for r in db.execute(
            "SELECT ts FROM bets WHERE mode = ? AND status = 'filled' AND ts >= ?" + stats.STRATEGY_SQL[self.strategy_filter()]
            + " ORDER BY ts DESC LIMIT 50", (self.mode(), now - 7 * 86400)).fetchall()]
        if len(ts) < 3:
            return None
        return {"seconds": (ts[0] - ts[-1]) / (len(ts) - 1), "trades": len(ts)}

    def _drb_wins(self):
        try:
            d = getattr(self.papertests, "deribit", None)
            return d.wins() if d is not None else None
        except Exception as e:
            log.warning("deribit wins: %s", e)
            return None

    def state(self):
        """Everything the dashboard shows, as one JSON-ready dict."""
        now = time.time()
        db = connect(self.cfg.db_path)
        try:
            which = self.strategy_filter()
            paper = stats.bet_summary(db, "paper", since=self.count_since().get("sim"), strategy=which)
            paper_all = stats.bet_summary(db, "paper", strategy=which)  # (the trade count: always all of them)
            live_total = stats.bet_summary(db, "live", strategy=which)
            starts = period_starts(now, self.cfg.timezone)
            live_today = stats.bet_summary(db, "live", since=starts["day"], strategy=which)
            paper_today = stats.bet_summary(db, "paper", since=starts["day"], strategy=which)
            for s in (paper, paper_all, live_total, live_today, paper_today):
                s.pop("rows")
            snaps = [t.snapshot for t in self.trackers]
            price_ages = [s.get("price_age") for s in snaps]
            book_ages = [s.get("book_age") for s in snaps]
            sources = {
                "price": {"ok": all(a is not None and a < 5 for a in price_ages),
                          "name": "Chainlink" if self.streaming else "Coinbase"},
                "polymarket": {"ok": all(a is not None and a < 15 for a in book_ages),
                               "lag": self.books.lag if self.books else None},
            }
            lab_state = None
            if self.lab is not None:
                lab_state = dict(self.lab, board=self.lab["board"][:40])
            stock_state = self.stocks.state(db, now) if self.stocks else None
            return {
                "now": now,
                "uptime": now - self.started_at,
                "streaming": self.streaming,
                "version": VERSION,
                "commit": COMMIT,
                "alerts": self._alerts(now),
                "control": self.health.report(now),
                "health": {
                    "data_since": self.recording_since(db),
                    "price_reconnects": self.prices.reconnects if self.prices else 0,
                    "book_reconnects": self.books.reconnects if self.books else 0,
                    "last_stream_error": (self.prices.last_error if self.prices else None),
                },
                "config": {"assets": list(self.cfg.assets), "window_minutes": self.cfg.window_minutes,
                           "min_edge": self.cfg.min_edge, "stake": self.cfg.stake_usd,
                           "min_seconds_left": self.cfg.min_seconds_left,
                           "max_seconds_left": self.cfg.max_seconds_left, "resolution": self.cfg.resolution,
                           "fee_rate": self.cfg.fee_rate, "fee_exponent": self.cfg.fee_exponent},
                "sources": sources,
                "errors": self.errors,
                "assets": [t.snapshot for t in self.main_trackers],
                "tickers": self._tickers(),
                "main": [dict(m, rule=lab.describe(m["variant"])) for m in self.main_strategies()],
                "mode": self.mode(),
                "trade_interval": self._trade_interval(db, now),
                "why_no_trades": self.why_no_trades(db, now),
                "last_trade_ts": db.execute("SELECT MAX(ts) FROM bets WHERE mode = ? AND status = 'filled'"
                                            + stats.STRATEGY_SQL[self.strategy_filter()],
                                            (self.mode(),)).fetchone()[0],
                "recommendation": self.recommendation(),
                "live_recommendation": self.recommendation("live"),
                "live_main": [dict(m, rule=lab.describe(m["variant"])) for m in self.live_main()], "refine": self.refine_view(), "consensus": self.consensus_view(),
                "versions": {"list": self.versions_view("sim"), "current": self.current_version()},
                "live_versions": {"list": self.versions_view("live"), "current": self.current_version("live")},
                "auto_push": {"sim": self.auto_push(), "live": self.auto_push("live")},
                "uniform_stake": {"sim": self.uniform_stake("sim"), "live": self.uniform_stake("live")},
                "auto_candidates": self.auto_candidates(),
                "lab_times": self.lab_times_view(), "lab_focus": self.lab_focus(),
                "lab_closed": self.lab_closed(), "lab_error": self.lab_error,
                "lab_mirror": dict(self.lab_mirror(), n=len(self.mirror_keys())), "livefit": self.livefit, "final": self.final_view(),
                "real_gap": self.real_gap,
                "lock_guard": self.guard_view(),
                "approval_mirror": self.mirrors(),
                "lagwatch": self.lagwatch_view(),
                "hub": self.hub_view(), "smart": self.smart_view(), "exit_shadow": self.exit_shadow_view(),
                "streaks": self.streaks, "predict": self.predict,
                "research_hidden": self.research_hidden(),
                "auto_copy": {k: dict(v, why=v.get("why") or self.__dict__.get("_auto_why", {}).get(k)) for k, v in self.auto_copies().items()},
                "strategy_names": self.strategy_names(), "starred": self.starred(), "real": self.real_view(db),
                "strategy_results": self.strategy_results(db),
                "strategy_twins": self.strategy_twins(db),
                "base_strategies": [f"{b['asset']}|{b['minutes']}|{b['variant']}" for b in self.base_strategies()],
                "removed_strategies": self.removed_strategies(),
                "removed_hidden": self.hidden_removed(),
                "deleted_strategies": sorted(self.deleted_strategies()),
                "strategy_lab": self.strategy_lab(),
                "strategy_rules": {_key(a, m, v): lab.describe(v) for a, m, v in
                                   self._owner_keys() | {tuple(k) for ks in self.removed_strategies().values() for k in ks}},
                "auto_calibration": self.calibration,
                "market_blend": self.market_blend,
                "blend_use": self.blend_use(),
                "operating_costs": dict(self.operating_costs(), claude_month=research.spent_since(db, starts["month"])),
                "stake_curve": self.stake_curve,
                "protections": self.protections(),
                "money": self.money(),
                "rr_research": self.rr_view(),
                "rr_auto": self.rr_auto(),
                "count_since": self.count_since(),
                "max_rules": self.max_rules(),
                "stake_research": self.stake_view(),
                "learning": self.learning,
                "paper": {"summary": paper, "summary_all": paper_all, "today": paper_today,
                          "feed": {m: stats.feed_agreement(db, m) for m in ("twap", "point")},
                          "bets": stats.recent_bets(db, "paper", 20, strategy="crypto"),
                          "bets_stocks": stats.recent_bets(db, "paper", 20, strategy="stocks")},
                "sim_strategies": self.sim_strategies(),
                "sim_limits": self.sim_limits(),
                "analysis": self.analysis,
                "readiness": self.readiness,
                "notify": self.notifier.status(),
                "drb": self._drb_wins(),  # (1.513: the 🐸 Deribit pilot's wins, for the cash register's toast)
                "live": {"status": self.live.status(), "total": live_total, "today": live_today,
                         # (would: at the price the order was sent at; book: at the price the book really had when
                         #  it arrived, which is what a refused order could have been bought at)
                         "bets": [dict(b, why=reject_reason(b["error"]) if b["status"] != "filled" else "", would=stats.would_have(b),
                                       book=stats.would_at_book(b, self.cfg.fee_rate, self.cfg.fee_exponent))
                                  for b in stats.with_need(db, stats.recent_bets(db, "live"))],
                         # (the share of the orders sent that got in: the owner's 85%, 30.10.2026)
                         "entry": {k: dict(zip(("sent", "filled"), db.execute(
                             "SELECT COUNT(*), COALESCE(SUM(status = 'filled'), 0) FROM bets WHERE mode = 'live'"
                             " AND status IN ('filled', 'rejected') AND ts >= ?", (now - secs,)).fetchone()))
                             for k, secs in (("day", 86400), ("week", 7 * 86400))},
                         "fill_first": dict(self.fill_first_status(), max=self.fill_cap(), caps=self.FILL_CAPS)},
                "dashboard": self._dashboard(db, starts),
                "positions": self._positions(db, now),
                "stocks": stock_state,
                "stocks_main": self._stocks_main_state(db, now, stock_state["board"] if stock_state else []),
                # Trades still running: their window hasn't closed (closed ones only wait for the result).
                "open_counts": dict(db.execute(
                    # One per card on the page (a market's window), however many strategies entered it.
                    "SELECT mode, COUNT(DISTINCT asset || '|' || minutes || '|' || window_start) FROM bets"
                    " WHERE status = 'filled' AND pnl IS NULL AND"
                    " (CASE WHEN minutes > 0 THEN window_start + minutes * 60 ELSE window_start END) > ?"
                    " GROUP BY mode", (now,)).fetchall()),
                "lab": {
                    "results": lab_state,
                    "markets_followed": len(self.trackers),
                    "variants": sum(len(t.variants) for t in self.trackers),
                    "variants_by_family": {f: sum(1 for t in self.trackers for v in t.variants if lab.family(v.key) == f)
                                           for f in lab.FAMILIES},
                    "min_bets": self.cfg.lab_min_bets, "oos_min_bets": self.cfg.lab_oos_min_bets,
                    "research": research.latest(db),
                    "research_configured": research.configured(),
                    "research_running": self.research_running,
                    "research_hour_utc": self.cfg.research_hour_utc,
                },
            }
        finally:
            db.close()
