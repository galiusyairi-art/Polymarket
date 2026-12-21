"""Atlas, the stocks bot: everything that runs on top of equity.py's data, in its own database file.

- The simulation in the system: one account trading forward from the day it was switched on, a day at a
  time (the same engine as the backtest: signals at the close, entries at the next open, the owner's money
  rules), kept in the database. Open trades are priced live (every few minutes, while the market is open).
- The brain, learning all the time: in turn for each strategy it tries a small change of its rules on the
  first 60% of the history (training), and takes it only if it does better there and also holds on the
  next 20% (validation: so it doesn't learn luck). The last 20% (the locked test) it never looks at: that's
  the honest result on data it didn't see. Each change is written down.
- News: the headlines of a few public feeds (markets, the economy, the Fed), the important ones marked, and
  every couple of hours a short summary in Hebrew by Claude (when the server has its key).
- After each close: the day's review by the expert panel (Claude), from the day's trades, the market's
  picture, what the brain changed and the news, with a plan for tomorrow.
"""

import datetime as dt
import json
import logging
import os
import random
import re
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from .marketdays import close_hm, in_session, is_trading_day, next_trading_day, prev_trading_day
from . import backfill, big4, deepreview, discovery, radar, radar_semi, radar_trade, equity, portbot, intraday, labrun, livelab, mentor, mentor_video, scalp, sizing, spend, streaks, ticket

log = logging.getLogger("polybot")
NY = ZoneInfo("America/New_York")

SETTINGS = {"account": 100_000.0, "risk_pct": 1.0, "max_position": 10_000.0, "max_open": 10, "regime": "primary",
            # (real money's own market filter: the simulation's "regime" is the simulation's only; None: as the
            #  simulation's, till it is set; see _regime_once)
            "regime_live": None,
            # (a new strategy starts in the lab only: out of the simulation and real money till the owner moves it)
            "strategies": {k: not v.get("new") for k, v in equity.STRATEGIES.items()}, "paper_on": True, "learn_on": True, "ibkr_on": False,
            # IBKR: the paper account, or real money ("live"), where each trade is only live_size dollars
            # until the owner sees it all works (his rule of 28.10.2026)
            "ibkr_mode": "paper", "live_size": 100.0,
            # (with the connection on: True sends every signal by itself; False, each waits for the owner's
            # yes on the hub: the same three modes as Polymarket's, simulation / on approval / automatic)
            "ibkr_auto": True,
            # The owner's two overrides of the system (everything else is the system's): the size of a real
            # trade (live_size) and the target as a multiple of the risk (None: each strategy's own, the
            # brain's; 0: no target, the trailing stop only). The target applies to the simulation too, so
            # the two run under the same rules.
            "rr_override": None,
            # Real money's own guards (the owner's settings, 28.10.2026; 0: none): no new entry once today's
            # loss in the real account reaches live_daily_loss dollars, or with live_max_open positions held.
            "live_daily_loss": 0.0, "live_max_open": 0,
            # (and the most a real trade may lose at its stop, in dollars; 0: the account's risk rule only)
            "live_risk": 0.0,
            # The mentor's signals (mentor.py, the owner 28.10.2026: automatic from the start, switched off here):
            # on / automatic (False: each waits for his yes), the stop when the mentor gives none (percent under
            # the entry; trailing or fixed), and whose messages count.
            "mentor_on": True, "mentor_auto": True, "mentor_stop_pct": 6.0, "mentor_trail": False,
            # (1.590, the owner 17.12.2026: "זהב מבוטל במנטור": his gold ignored, never traded, never mailed; his gold
            #  records left to the owner by hand. False needs the owner's confirm_live in real money)
            "mentor_gold_off": True,
            # (1.589, the owner 17.12.2026: a message of several instruments, each with its own clear exit / reduce /
            #  stop words, is split and done; False: mailed only, as before)
            "mentor_multi_live": True,
            "mentor_author": "Raz Gamliel",
            # (1.493; the owner, 01.12.2026: "always an IBKR trailing stop of 5%, whatever stop he gives": every mentor
            #  trade's stop, long or short; mentor_stop_pct / mentor_trail above are no longer read)
            "mentor_trail_pct": 5.0,
            # (1.522, the owner, 06.12.2026: "the trade's size is always $6,000": a full one of his; "חצי" half of it)
            "mentor_size": 6000.0,
            # (1.510, the chaos review of 04.12.2026: only his full template (an entry now or at a price, a STOP, a risk)
            #  goes by itself; his quick line ("IONQ כמות מלאה") waits for the owner unless this is on. His risk in one
            #  instrument, its lots together, at the trailing stop's distance, at most this percent of the account)
            "mentor_quick_auto": False, "mentor_max_risk_pct": 10.0,
            # (1.531, the owner's yes 09.12.2026: the relay's watch, its heartbeat and canary, in Israel's hours, Sunday to
            #  Friday (Saturday when relay_sat); detection only)
            "relay_watch_on": True, "relay_from": "07:00", "relay_to": "24:00", "relay_sat": False,
            # The live lab (livelab.py, the owner 28.10.2026): experiment 1 every day in real time on the whole
            # market (each variant's simulation); the ones the owner moves to real money trade there (lanes).
            "livelab_on": True,
            # What the research may spend (the owner, 11.11.2026: "it must come down to a few dollars a day"): the level
            # of the trade ticket's deep pass (ticket.TIERS: eco / balanced / max) and a cap a day in dollars (0: none;
            # spend.py keeps the count).
            "research_tier": "balanced", "research_cap": 3.0,
            # The size and the number open at once (sizing.py, the owner 29.10.2026): the research's answer becomes
            # every strategy's by itself (False: shown only); the most the account may fall, its bound.
            "sizing_auto": True, "sizing_dd": 20.0,
            # Each strategy's place (the owner, 29.10.2026: lab -> simulation -> real money, as Polybot's): in the
            # simulation and with real money, "on" / "paused" (no new entries, its open trades go on) / "out".
            # None: from "strategies" (the simulation's), and real money as the simulation (the behaviour till then).
            "lanes": None}
LIVE_SIZE_MAX = 50_000.0  # (a typo's guard, not a limit)

# The brain's search: the values each rule may take (the target at least 3 times the risk, the owner's rule).
SEARCH = {"stop_atr": (1.5, 2.0, 2.5, 3.0), "rr": (3.0, 4.0, 5.0, 0.0), "breakeven_r": (0.0, 0.5, 1.0, 1.5),
          "trail_r": (1.0, 1.5, 2.0), "trail_atr": (2.0, 2.5, 3.0), "max_hold": (5, 10, 15, 20),
          "rsi_max": (5, 10, 15), "vol_mult": (1.3, 1.5, 2.0), "swing_days": (20, 30, 40), "gap": (0.03, 0.04, 0.06),
          "entry": equity.ENTRIES, "limit_atr": (0.25, 0.5, 1.0), "max_stop_pct": (0.04, 0.06, 0.08, 0.10, 0.0)}
NAMES = {"stop_atr": "סטופ (ATR)", "rr": "יעד (פי הסיכון)", "breakeven_r": "סטופ לכניסה אחרי", "trail_r": "סטופ נגרר מ-",
         "trail_atr": "מרחק הסטופ הנגרר", "max_hold": "ימים לכל היותר", "rsi_max": "RSI מתחת ל-", "vol_mult": "מחזור פי",
         "swing_days": "ימי המהלך", "gap": "פער מינימלי", "entry": "כניסה", "limit_atr": "כניסה מתחת לסגירה (ATR)",
         "max_stop_pct": "סטופ לכל היותר (%)"}
MIN_TRADES = 30  # on the training data, for a change to count
MIN_VAL_TRADES = 10  # on the validation data
BRAIN_VERSION = 5  # (1 chose on the data now in the locked test; 2 on entries at the open only; 3 without the stop's cap;
# 4 with a stop that rose only from some profit on: dropped)
LEARN_SECONDS = 3  # between two tries, at least
# ...and this many times the try's own time (21.11.2026: the learning had 10 to 12% of the one processor all day and all
# night, beside a trading loop that is short of it at the busy hours; the daily data it learns from changes once a day.
# A try and its rest: a twenty-fifth of the time at most)
LEARN_LOAD = 24

FEEDS = (
    ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
    ("Yahoo Finance", "https://finance.yahoo.com/news/rssindex"),
    ("הפד", "https://www.federalreserve.gov/feeds/press_all.xml"),
)
IMPORTANT = re.compile(r"\b(fed|fomc|powell|rate|rates|inflation|cpi|ppi|pce|jobs|payrolls?|unemployment|tariffs?|war|"
                       r"sanctions?|recession|trump|white house|treasury|yields?|earnings|guidance|downgrade|upgrade|"
                       r"bankrupt\w*|merger|acquisition|opec|oil|china|s&p|nasdaq|dow)\b", re.I)
# (headlines about a household's money or about people, not the market: a "rate" of a mortgage isn't the Fed's)
NOT_MARKET = re.compile(r"\b(mortgages?|refinanc\w*|credit cards?|retire\w*|401\(k\)|social security|personal finance|"
                        r"savings accounts?|cd rates?|lawsuits?|sues?|sued|celebrit\w*|wedding|divorce|horoscope|recipes?|"
                        r"my (husband|wife|son|daughter|mom|dad)|i'm \d+|ask an advisor|moneyist)\b", re.I)
NEWS_SUMMARY_HOURS = 2
MODEL = "claude-opus-5-5"



def side_of(o):
    """+1 for a long order record, -1 for a short (the mentor's shorts, 1.493): (exit - entry) x side x shares is its
    profit, and its stop is under the price times the side."""
    return -1 if o.get("side") == "short" else 1


def live_qty(qty, price, size):
    """Real money's shares: at most `size` dollars' worth of the simulation's `qty`, and never less than one share (the
    owner, 09.11.2026, asked whether a share dearer than a trade's amount should go as one share: "yes"). The loss at
    the stop stays capped by live_risk where the owner set one."""
    return max(1, min(int(qty), int(size // price))) if price > 0 and qty >= 1 else 0


def entry_mode(order, intraday=False):
    """How an Atlas order enters (1.511; the owner, 04.12.2026: a label on every order, to compare by entry timing):
    "opg" at the open, "next_stop" / "next_limit" the next session's buy-stop / limit, "intraday_*" the same sent during
    the session, "market" the owner's own at the market now."""
    kind = order[0] if order else None
    if kind is None:
        return "opg"
    if kind == "market":
        return "market"
    return ("intraday_" if intraday else "next_") + str(kind)

class Atlas:
    def __init__(self, equities):
        self.eq = equities
        self.store = equities.store
        self.store._x("CREATE TABLE IF NOT EXISTS atlas_kv (key TEXT PRIMARY KEY, value TEXT)")
        self.lock = threading.Lock()
        self.mentor_mail_lock = threading.Lock()  # (the mentor's messages waiting for their mail: added and taken under it)
        self.quotes = {}  # symbol -> {"price", "ts", "bars": [(ts, o, h, l, c)]}: today's, while the market is open
        self.status = {"learning": False, "tried": 0, "news_error": None, "review_error": None, "quotes_error": None}
        self._tests = (None, None)
        self.ibkr = None  # the IB Gateway connection (ibkr.py), made when the owner switches it on
        self._data_gw = None  # the live lab's market data, on a connection of its own (data_gateway)
        self.ib_lock = threading.Lock()
        self._mail_lock = threading.Lock()  # (the mail queue: added to by the trading, taken by the mail loop)  # (the minute's IBKR pass and the owner's own orders, one at a time)
        self._notes_lock = threading.Lock()
        self.lab_bars = scalp.Bars(os.path.join(os.path.dirname(os.path.abspath(self.store.path)), "atlas_minutes"))
        self._lab_run_lock = threading.Lock()
        # (the four: TQQQ, BITX, SNDK, PLTR on one-minute bars, its own book and tab; the owner, 23.11.2026: big4.py)
        self.big4 = big4.Big4(self, os.path.join(os.path.dirname(os.path.abspath(self.store.path)), "atlas_big4"))
        # (the floor & ceiling radar of the Big 4 tab: its watchlist's live charts; 11.12.2026. Its trading mode (1.570):
        #  the owner's own entries from a chart, on the radar's own IBKR connection, radar_trade.py)
        self.radar = radar.Radar(self)
        self.radar.trade = radar_trade.RadarTrade(self, self.radar)
        # (1.591: the semi-automatic mode, the owner & advisor's spec of 17.12.2026: a stock armed, a long on its next
        #  locked floor, out on its next locked ceiling; SIM after every restart, nothing armed: radar_semi.py)
        self.radar.semi = radar_semi.RadarSemi(self, self.radar, self.radar.trade)
        # (1.605: the owner brain, the owner & advisor's spec of 18.12.2026: every owner action on the radar and what he
        #  chose not to do, with a causal snapshot; recording only: owner_brain.py)
        try:
            from . import owner_brain
            self.radar.brain = owner_brain.OwnerBrain(self)
        except Exception as e:  # (recording only: never a reason for the bot not to start)
            log.warning("Owner brain: %s", e)
            self.radar.brain = None
        # (1.610: the signal quality v1, the owner & advisor's Ship Now Spec of 21.12.2026: each live mark's score and
        #  its outcome logged for the calibration; display and logging only: signal_quality.py)
        try:
            from . import signal_quality
            self.radar.qlog = signal_quality.QualityLog(self.radar, getattr(self, "store", None))
        except Exception as e:  # (logging only: never a reason for the bot not to start)
            log.warning("Signal quality: %s", e)
            self.radar.qlog = None
        # (1.584: the radar's black box and its three shadow arms, the owner & advisor's spec of 15.12.2026: shadow only,
        #  on an IBKR connection of its own, client id +3, data only: discovery.py)
        self.discovery = discovery.Discovery(self)
        self.backfill = backfill.Backfill(self)  # (years of IBKR's minute bars, at night: the owner, 09.11.2026)
        self._lab_busy = False
        self._streaks_busy = False
        self._sizing_busy = False
        self.mentor = mentor.Mentor(self)
        self.videos = mentor_video.Videos(self)  # (1.517: his videos, information only: their own thread)
        self.livelab = livelab.LiveLab(self)
        self.spend = spend.Ledger(self)  # (what the research costs: the ticket's deep pass and the deep review)
        self.portbot = portbot.PortBot(self)  # (the portfolio bot: its own tab, 17.11.2026)
        if not self._get("live_max_open_30") and self._get("settings") is not None:  # (a new install keeps the defaults)
            # (the owner, 18.11.2026: "raise the real money's limit to 30": once, his own setting; he can change it back in
            # the settings as any other)
            S = self._get("settings")
            S["live_max_open"] = 30
            self._set("settings", S)
            self._set("live_max_open_30", True)
        if not self._get("mentor_cap_10") and self._get("settings") is not None:
            # (1.523, the owner, 07.12.2026: "I trust my mentor with my eyes closed: make the cap 10%". Once, his own
            # setting; he can change it in the mentor's settings, "תקרת סיכון לנכס")
            S = self._get("settings")
            S["mentor_max_risk_pct"] = 10.0
            self._set("settings", S)
        if not self._get("mentor_cap_10"):
            self._set("mentor_cap_10", True)
        self._focus_once()
        self._regime_once()
        self._burst_shadow_once()

    # The owner, 24.11.2026, of no entry since 19.11 ("why were there no entries lately?"): the market's filter, the S&P
    # under its 200-day average since 18.11, shut every signal out (27 on the last day). On the five years of daily bars
    # each of the seven strategies did better without it: pullback +81.5R with it and +115.1R without (the deepest fall
    # 10.4% and 9.5%), gap +27.3R and +35.4R (7.4% and 5.7%); the trades it shut out made +0.25R each in pullback (123
    # of them, 90% between +0.06 and +0.45) against +0.09R for the rest. Said to him with it: the hundred stocks are the
    # ones that survived, there is no crash like 2008 in the data, and the last two months lost in all seven. His word:
    # "yes, separate the setting. And take the filter off live trading too: the positions are in very little money
    # anyway, so it doesn't really matter". Once: the filter is two settings, the simulation's and real money's, and
    # both are off; each is his to switch back in the settings.
    def _regime_once(self):
        if self._get("regime_split_20261124"):
            return
        if self._get("settings") is None:  # (a new system: nothing of the owner's to change, and never later)
            self._set("regime_split_20261124", True)
            return
        S = self._get("settings")
        S["regime"], S["regime_live"] = "off", "off"
        self._set("settings", S)
        self._set("regime_split_20261124", True)
        log.warning("Atlas: the market's filter is off, in the simulation and for real money (each its own setting now)")

    # The owner, 23.11.2026: "take the two best strategies and let them be the only ones that run with real money. There
    # are too many strategies and trades, I want quality. Choose the two most profitable, put them in live trading and
    # take the rest out of it; they stay in the simulation. The market fell a lot this month: the two best even if one of
    # them is losing now." Judged on five years of daily bars of the hundred stocks, each strategy as its own account
    # with his money rules (all seven lost in the last 60 days):
    #   pullback  978 trades, profit factor 1.32, +81.5R, every year in profit, the deepest fall 10.4%
    #   gap       152 trades, profit factor 1.42, +27.3R, every year in profit, the deepest fall 7.4% (the fewest trades)
    #   burst_id  556 trades, 1.30, +51.9R, but -21.8R in the last six months; fib 1.20; breakout 1.17 (two losing
    #   years); breakout_id 1.07; pullback_id 1.02 (losing in 2025 and 2026).
    # One buys a fall inside a rising trend and the other a jump on news: they don't make the same trades. Once: real
    # money's lanes are these two, every other one (the intraday ones too) is out of real money, the simulation's lanes
    # are left as they are. ("Without the scanner of the hundred stocks: take it down completely": the morning's research
    # and V9, the rule that traded only its list, were switched off here that day, and their code is gone since.)
    LIVE_TWO = ("pullback", "gap")

    def gateway_public(self, now=None):
        """For the workflow that watches the gateway's machine (.github/workflows/ibgw-watch.yml; the owner, 23.11.2026:
        "make it automatic, so I don't have to report problems"): is the broker's connection wanted, is it up, and if it
        is down, is it the machine that doesn't answer and for how long. Nothing else: this is read without a sign-in."""
        now = now or time.time()
        since = self.status.get("ibkr_down_since")
        return {"on": bool(self.settings().get("ibkr_on")), "up": not since,
                "kind": self.status.get("ibkr_down_kind") if since else None, "down_for": int(now - since) if since else 0}

    def _burst_shadow_once(self):
        """(1.500; the owner, 03.12.2026, on the panel's finding: burst_id, 203 real orders and 6 fills, its edge no better
        than a random entry in 9 years and negative in the last 6 months: "burst_id to a shadow card") Once: out of real
        money, kept in the simulation (its shadow); its entries still waiting at IBKR are cancelled (_burst_cancel)."""
        if self._get("burst_shadow_20261203") or self._get("settings") is None:
            return
        s = self.settings()
        L = self.lanes(s)
        if "burst_id" in L["live"]:
            L["live"]["burst_id"] = "out"
            if L["sim"].get("burst_id") != "on":  # (the shadow is the simulation's: paper only)
                L["sim"]["burst_id"] = "on"
                s.setdefault("strategies", {})["burst_id"] = True
                s.setdefault("lanes_since", {}).setdefault("sim", {})["burst_id"] = dt.datetime.now(NY).date().isoformat()
            s["lanes"] = L
            self._set("settings", s)
            self.note("lane", "💵 כסף אמיתי · burst_id", "הוצאה לכרטיס צל: ממשיכה רק בסימולציה (ההחלטה שלך, 03.12)")
        self._set("burst_shadow_20261203", True)
        log.warning("Atlas: burst_id out of real money (a shadow card)")

    def _burst_cancel(self, now, gateway=None):
        """burst_id's real entries still waiting at IBKR, cancelled, after it left real money (1.500): tried at each pass
        till none is left; a failure (the gateway down) waits for the next."""
        if self._get("burst_cancel_done") or not self._get("burst_shadow_20261203"):
            return
        if self.lanes()["live"].get("burst_id") == "on":  # (the owner put it back himself: his)
            self._set("burst_cancel_done", True)
            return
        st = self._get("ibkr", {"orders": {}})
        left = [k for k, o in st["orders"].items() if o.get("strategy") == "burst_id" and o.get("status") == "sent"
                and not o.get("manual") and not o.get("filled")]
        for k in left:
            try:
                self.cancel_order(k, now=now, gateway=gateway)
            except ValueError as e:
                log.warning("Atlas: cancelling burst_id's %s: %s", k, e)
                if "אינטראקטיב:" in str(e):
                    return  # (IBKR didn't answer: at the next pass)
        self._set("burst_cancel_done", True)

    def _focus_once(self):
        if self._get("focus_20261123") or self._get("settings") is None:
            return
        s = self.settings()
        L = self.lanes(s)
        today = dt.datetime.now(NY).date().isoformat()
        for k in L["live"]:
            want = "on" if k in self.LIVE_TWO else "out"
            if want == "on" and L["live"][k] != "on":
                s.setdefault("lanes_since", {}).setdefault("live", {})[k] = today
            L["live"][k] = want
        s["lanes"] = L
        self._set("settings", s)
        self._set("focus_20261123", True)
        log.warning("Atlas: real money runs %s only", " and ".join(self.LIVE_TWO))

    # ---------- the stored state ----------
    def _get(self, key, default=None):
        rows = self.store._x("SELECT value FROM atlas_kv WHERE key = ?", (key,))
        return json.loads(rows[0][0]) if rows else default

    # what the page's slow part is made of: a change to one of these and the next page has it at once (view())
    # ("paper" and "brain" left out, 07.11.2026, the audit: the simulation writes them every minute, so the slow part was
    # worked out again on every look; their changes reach the page within the slow part's 30 seconds)
    # (18.11.2026, the owner: "Atlas and Polybot take ages to load". Only what the owner himself changes makes the next page
    # wait for the slow part, VIEW_NOW; what the system writes on its own, VIEW_KEYS and the lab's, the sizing's and the
    # tests' keys, is worked out behind the page, which shows meanwhile what it had: see _slow_part)
    VIEW_NOW = ("settings", "lanes")
    VIEW_KEYS = ("news", "news_summary", "reviews", "audit", "streaks")

    def _set(self, key, value):
        self.store._x("INSERT OR REPLACE INTO atlas_kv VALUES (?, ?)", (key, json.dumps(value)))
        if key in self.VIEW_NOW:
            self.__dict__["_view_gen"] = self.__dict__.get("_view_gen", 0) + 1
        elif key in self.VIEW_KEYS or key.startswith(("lab", "sizing", "test")):
            self.__dict__["_view_soft"] = self.__dict__.get("_view_soft", 0) + 1

    def settings(self):
        s = {**SETTINGS, **self._get("settings", {})}
        s["strategies"] = {**SETTINGS["strategies"], **(s.get("strategies") or {})}
        return s

    def set_settings(self, changes):
        s = self.settings()
        for k, v in (changes or {}).items():
            if k == "strategies":
                s["strategies"].update({x: bool(on) for x, on in v.items() if x in equity.STRATEGIES})
                if s.get("lanes"):
                    for x, on in v.items():
                        if x in equity.STRATEGIES and (s["lanes"].get("sim") or {}).get(x) != "paused":
                            s["lanes"].setdefault("sim", {})[x] = "on" if on else "out"
            elif k in ("regime", "regime_live"):
                if v not in ("off", "primary", "both"):
                    raise ValueError("bad request")
                s[k] = v
            elif k in ("paper_on", "learn_on", "ibkr_on", "ibkr_auto", "mentor_on", "mentor_auto", "mentor_trail", "mentor_quick_auto",
                       "mentor_multi_live"):
                if k in ("ibkr_on", "ibkr_auto", "mentor_on", "mentor_auto", "mentor_quick_auto", "mentor_multi_live") and v \
                        and s.get("ibkr_mode") == "live" and not s.get(k) \
                        and not (changes or {}).get("confirm_live"):
                    raise ValueError("מסחר בכסף אמיתי צריך את האישור שלך")
                s[k] = bool(v)
            elif k == "mentor_gold_off":
                if not v and s.get(k, True) and s.get("ibkr_mode") == "live" and not (changes or {}).get("confirm_live"):
                    raise ValueError("מסחר בכסף אמיתי צריך את האישור שלך")
                s[k] = bool(v)
            elif k == "research_tier":
                if v not in ticket.TIERS:
                    raise ValueError("bad request")
                s[k] = v
            elif k == "research_cap":
                v = float(v or 0)
                if not 0 <= v <= 500:
                    raise ValueError("תקציב יומי: בין $0 ל-$500")
                s[k] = v
            elif k == "ibkr_mode":
                if v not in ("paper", "live"):
                    raise ValueError("bad request")
                if v == "live" and s.get("ibkr_mode") != "live" and not (changes or {}).get("confirm_live"):
                    raise ValueError("מעבר לכסף אמיתי צריך את האישור שלך")
                s[k] = v
            elif k == "rr_override":
                if v in (None, "", "system"):
                    s[k] = None
                else:
                    v = float(v)
                    if not (v == 0 or 1 <= v <= 10):
                        raise ValueError("יחס סיכון / סיכוי: בין 1 ל-10 (או 0: בלי יעד, רק הסטופ הנגרר)")
                    s[k] = v
            elif k in ("live_daily_loss", "live_max_open", "live_risk"):
                v = float(v or 0)
                if v < 0 or (k == "live_max_open" and v > 100) or (k in ("live_daily_loss", "live_risk") and v > LIVE_SIZE_MAX):
                    raise ValueError("bad request")
                s[k] = int(v) if k == "live_max_open" else v
            elif k == "mentor_stop_pct":
                v = float(v)
                if not 1 <= v <= 30:
                    raise ValueError("הסטופ כשהמנטור לא נותן: בין 1% ל-30%")
                s[k] = v
            elif k == "mentor_trail_pct":
                v = float(v)
                if not 1 <= v <= 30:
                    raise ValueError("הסטופ הנגרר של המנטור: בין 1% ל-30%")
                s[k] = v
            elif k == "mentor_size":
                v = float(v)
                if not 100 <= v <= 50_000:
                    raise ValueError("הסכום לעסקה של המנטור: בין $100 ל-$50,000")
                s[k] = v
            elif k == "mentor_max_risk_pct":
                v = float(v)
                if not 0.05 <= v <= 10.0:
                    raise ValueError("תקרת הסיכון של המנטור בנכס אחד: בין 0.05% ל-10% מהתיק")
                s[k] = v
            elif k in ("lanes", "lanes_since"):
                continue  # (set_lane only)
            elif k in ("livelab_on", "sizing_auto"):
                s[k] = bool(v)
            elif k == "sizing_dd":
                v = float(v)
                if not 5 <= v <= 50:
                    raise ValueError("הנפילה המקסימלית: בין 5% ל-50%")
                s[k] = v
            elif k == "livelab_paper":
                continue  # (gone: no paper account in Atlas, the owner 29.10.2026)
            elif k == "mentor_author":
                s[k] = str(v or "").strip()[:60]
            elif k in ("relay_watch_on", "relay_sat"):
                s[k] = bool(v)
            elif k in ("relay_from", "relay_to"):
                from .mentor_relay import valid_hm
                s[k] = valid_hm(v, end=k == "relay_to")
            elif k == "live_size":
                v = float(v)
                if not 10 <= v <= LIVE_SIZE_MAX:
                    raise ValueError(f"סכום לטרייד בכסף אמיתי: בין $10 ל-${LIVE_SIZE_MAX:,.0f}")
                s[k] = v
            elif k in ("account", "risk_pct", "max_position", "max_open"):
                v = float(v)
                if k == "risk_pct" and not 0.1 <= v <= 2.0:
                    raise ValueError("סיכון לטרייד: בין 0.1% ל-2% (הכלל שלך)")
                if k == "max_open":
                    v = int(v)
                if v <= 0:
                    raise ValueError("bad request")
                s[k] = v
        self._set("settings", s)
        return s

    LANE_STATES = ("on", "paused", "out")

    def lanes(self, s=None):
        """{"sim": {strategy: state}, "live": {...}} (see SETTINGS["lanes"]): the swing strategies, and the
        intraday ones (livelab.LIVE: out of both till the owner moves them). Only the strategies there are now: a
        stored lane of one that is gone (V9, the morning's list's, till 23.11.2026) is left out."""
        s = s or self.settings()
        stored = s.get("lanes") or {}
        sim = {k: (stored.get("sim") or {}).get(k) or ("on" if s["strategies"].get(k, True) else "out") for k in equity.STRATEGIES}
        live = {k: (stored.get("live") or {}).get(k) or sim[k] for k in equity.STRATEGIES}
        for k in livelab.LIVE:
            sim[k] = (stored.get("sim") or {}).get(k) or "out"
            live[k] = (stored.get("live") or {}).get(k) or "out"
        return {"sim": sim, "live": live}

    def set_lane(self, mode, kind, state, confirm_live=False):
        """A strategy into / out of the simulation or real money, or paused there (the owner's)."""
        intraday = kind in livelab.LIVE
        if mode not in ("sim", "live") or not (kind in equity.STRATEGIES or intraday) or state not in self.LANE_STATES:
            raise ValueError("bad request")
        s = self.settings()
        L = self.lanes(s)
        if mode == "live" and state == "on" and L["live"][kind] != "on" and (s.get("ibkr_mode") == "live" or intraday) and not confirm_live:
            raise ValueError("מסחר בכסף אמיתי צריך את האישור שלך")
        if L[mode][kind] == "out" and state == "on":  # (its record there starts today)
            s.setdefault("lanes_since", {}).setdefault(mode, {})[kind] = dt.datetime.now(NY).date().isoformat()
        L[mode][kind] = state
        s["lanes"] = L
        if mode == "sim" and not intraday:  # (the simulation's own switch, read across the code)
            s["strategies"][kind] = state == "on"
        self._set("settings", s)
        name = scalp.NAMES[kind] if intraday else equity.STRATEGIES[kind]["name"]
        self.note("lane", f"{'🧪 סימולציה' if mode == 'sim' else '💵 כסף אמיתי'} · {kind if intraday else ''} {name[:60]}",
                  {"on": "פועלת", "paused": "מושהית", "out": "הוצאה"}[state])
        return self.lanes()

    def port(self):
        s = self.settings()
        return {**equity.DEFAULTS, **{k: s[k] for k in ("account", "risk_pct", "max_position", "max_open", "regime")}}

    def port_live(self):
        """Real money's account rules: the simulation's, with real money's own market filter."""
        s = self.settings()
        return {**self.port(), "regime": s.get("regime_live") or s["regime"]}

    def brain(self):
        return self._get("brain", {}) if self._get("brain_v") == BRAIN_VERSION else {}

    def plans(self, kinds=None, system=False):
        """The system's rules for each strategy: the brain's, once it learned something, else the defaults;
        the account's rules from the settings."""
        s, b, port = self.settings(), self.brain(), self.port()
        kinds = kinds or [k for k, on in s["strategies"].items() if on]
        out = {k: {**equity.plan_for(k, (b.get(k) or {}).get("params")), **{x: port[x] for x in
                   ("account", "risk_pct", "max_position", "max_open", "regime")}} for k in kinds}
        if s.get("rr_override") is not None and not system:  # (the owner's target, for the simulation and IBKR alike)
            for P in out.values():
                P["rr"] = s["rr_override"]
        return out

    # ---------- the simulation in the system ----------
    def paper_book(self):
        return self._get("paper")

    def paper_step(self):
        """The simulation, from where it stopped to the last day with data (or its first day, when started)."""
        s = self.settings()
        if not s["paper_on"]:
            return
        with self.eq.lock:
            prepared = self.eq.prepared
        spy = prepared.get("SPY")
        if not spy:
            return
        book = self.paper_book()
        # (every strategy's rules for the trades it has open; only the simulation's running ones enter)
        plans, port = self.plans(list(equity.STRATEGIES)), self.port()
        active = {k for k, st in self.lanes()["sim"].items() if st == "on"}
        with self.lock:
            if book is None:
                book = equity.new_book(port["account"])
                book["started"] = spy["day"][-1]
                days = [spy["day"][-1]]  # (it starts with today's signals, for tomorrow's open)
            else:
                days = [d for d in spy["day"] if d > (book["last"] or "")]
            before_open = {t.get("id") for t in book["open"]}
            before_closed = len(book["trades"])
            for d in days:
                book["pending"] = [tuple(x) for x in book["pending"]]
                equity.step(book, prepared, d, plans, port, signals=True, active=active)
            if days:
                self._shadow_pullback(prepared, days, plans, port)
                self._preclose_final(prepared, days, port)
                book["skipped"] = book.get("skipped", [])[-100:]
                self._set("paper", book)
                # The trades that opened and closed, for the mails (a trade opened and closed in the days
                # caught up on gets both).
                closed = book["trades"][before_closed:]
                opened = [t for t in book["open"] if t.get("id") not in before_open]
                opened += [{**t, "day": t["in"]} for t in closed if t["id"] not in before_open]
                self.queue_mails("sim", opened, closed)
                log.warning("Atlas: the simulation is at %s (%d open, %d closed)", book["last"], len(book["open"]), len(book["trades"]))

    # The shadow card of the pullback's entry (1.500; the owner, 03.12.2026, "yes" to the panel's card): every evening's
    # pullback signals, whatever the simulation had room for, each with its limit now (close - limit_atr ATR) and the
    # card's (close - SHADOW_PB_ATR ATR). Nothing is sent. Read through the research route (view=atlas_orders,
    # "shadow_pb"); the verdict by the rules in STATUS.md, against the days' real bars.
    SHADOW_PB_ATR = 0.25
    SHADOW_PB_KEEP = 600

    def _shadow_pullback(self, prepared, days, plans, port):
        P = plans.get("pullback")
        if not P:
            return
        rows = self._get("shadow_pb") or {}
        for d in days:
            try:
                sigs = equity.signals_for(prepared, d, {"pullback": P}, port)
            except Exception as e:
                log.warning("Atlas: the pullback's shadow card on %s: %s", d, e)
                continue
            for kind, sym, stop, ceiling, order in sigs:
                p = prepared.get(sym)
                i = p and p["index"].get(d)
                if i is None or not p["atr"][i]:
                    continue
                c, a = p["c"][i], p["atr"][i]
                rows[f"pullback:{sym}:{d}"] = {"symbol": sym, "day": d, "close": round(c, 4), "atr": round(a, 4),
                                               "limit": order[1] if order and order[0] == "limit" else None,
                                               "limit_atr": P.get("limit_atr"), "shadow": round(c - self.SHADOW_PB_ATR * a, 2),
                                               "stop": round(stop, 2), "ceiling": ceiling and round(ceiling, 2)}
        if len(rows) > self.SHADOW_PB_KEEP:
            rows = dict(sorted(rows.items(), key=lambda kv: kv[1]["day"])[-self.SHADOW_PB_KEEP:])
        self._set("shadow_pb", rows)

    # The pre-close shadow card (1.511; the owner, 04.12.2026, "only the label and the 15:50 log", after the team's verdict
    # on an outside plan): at close - PRECLOSE_AT minutes, today's bar still forming (Yahoo) as if it were the day's, and
    # the pullback / fib signals it gives; at close - PRECLOSE_LATE, their price again (where a 15:55 entry would be); in
    # the evening, the day's real signals beside them (a signal that flipped either way). Nothing is ever sent. Read
    # through the research route (view=atlas_orders, "shadow_preclose"); the verdict by the rules in STATUS.md.
    PRECLOSE_KINDS = ("pullback", "fib")
    PRECLOSE_AT = 12
    PRECLOSE_LATE = 5
    PRECLOSE_KEEP = 1500
    PRECLOSE_PAUSE = 0.25  # (seconds between two symbols' fetches, as the evening refresh)

    def preclose_tick(self, now=None, wait=False):
        """From tick: the card's two moments of a trading day, each in a thread of its own (never the minute's tick)."""
        now = now or time.time()
        t = dt.datetime.fromtimestamp(now, NY)
        d = t.date().isoformat()
        if not is_trading_day(t.date()) or self.status.get("preclose_busy"):
            return None
        h, m = close_hm(t.date())
        left = (t.replace(hour=h, minute=m, second=0, microsecond=0) - t).total_seconds() / 60
        days = self._get("shadow_preclose_days") or {}
        go = None
        if self.PRECLOSE_LATE < left <= self.PRECLOSE_AT and d not in days:
            go = lambda: self._preclose_snap(d)
        elif 0 < left <= self.PRECLOSE_LATE and d in days and not days[d].get("late_ts"):
            go = lambda: self._preclose_late(d)
        if go is None:
            return None
        self.status["preclose_busy"] = True

        def run():
            try:
                go()
            except Exception as e:
                log.warning("Atlas pre-close shadow card: %s", e)
            finally:
                self.status["preclose_busy"] = False
        if wait:
            run()
        else:
            threading.Thread(target=run, daemon=True, name="atlas-preclose").start()
        return True

    def _preclose_snap(self, d):
        with self.eq.lock:
            prepared = dict(self.eq.prepared)
        fetch = getattr(self, "forming_fetch", None) or equity.fetch_forming
        prov, at, errors = {}, {}, 0
        for sym in ("SPY",) + tuple(x for x in equity.UNIVERSE if x in prepared):
            p = prepared.get(sym)
            if not p or not p["day"] or p["day"][-1] >= d:
                continue
            try:
                bar = fetch(sym)
            except Exception:
                bar, errors = None, errors + 1
            if self.PRECLOSE_PAUSE:
                time.sleep(self.PRECLOSE_PAUSE)
            if not bar or bar[0] != d:
                continue
            bars = list(zip(p["day"], p["o"], p["h"], p["l"], p["c"], p["v"])) + [tuple(bar[:6])]
            prov[sym], at[sym] = equity.prepare(bars), bar[6]
        sigs = equity.signals_for(prov, d, self.plans(list(self.PRECLOSE_KINDS)), self.port()) if "SPY" in prov else []
        rows = self._get("shadow_preclose") or {}
        for kind, sym, stop, ceiling, order in sigs:
            p = prov[sym]
            i = p["index"][d]
            rows[f"{kind}:{sym}:{d}"] = {"day": d, "kind": kind, "symbol": sym, "prov": True, "final": None,
                                         "p_at": round(p["c"][i], 4), "at": at.get(sym), "vol_so_far": p["v"][i],
                                         "atr": p["atr"][i] and round(p["atr"][i], 4), "stop": round(stop, 2),
                                         "order": order, "ceiling": ceiling and round(ceiling, 2)}
        if len(rows) > self.PRECLOSE_KEEP:
            rows = dict(sorted(rows.items(), key=lambda kv: kv[1]["day"])[-self.PRECLOSE_KEEP:])
        self._set("shadow_preclose", rows)
        days = self._get("shadow_preclose_days") or {}
        days[d] = {"ts": time.time(), "symbols": len(prov), "errors": errors, "signals": len(sigs)}
        self._set("shadow_preclose_days", dict(sorted(days.items())[-120:]))
        log.warning("Atlas pre-close shadow card %s: %d symbols, %d signals", d, len(prov), len(sigs))

    def _preclose_late(self, d):
        fetch = getattr(self, "forming_fetch", None) or equity.fetch_forming
        rows = self._get("shadow_preclose") or {}
        for k, r in rows.items():
            if r["day"] == d and r.get("prov") and r.get("p_late") is None:
                try:
                    bar = fetch(r["symbol"])
                except Exception:
                    bar = None
                if bar and bar[0] == d:
                    r["p_late"], r["at_late"] = round(bar[4], 4), bar[6]
                if self.PRECLOSE_PAUSE:
                    time.sleep(self.PRECLOSE_PAUSE)
        self._set("shadow_preclose", rows)
        days = self._get("shadow_preclose_days") or {}
        if d in days:
            days[d]["late_ts"] = time.time()
            self._set("shadow_preclose_days", days)

    def _preclose_final(self, prepared, days, port):
        """The day's real signals (its final bar) beside the ones seen before the close: each row's "final", and the ones
        the snapshot missed added with prov False. Only for a day the card looked at."""
        looked = self._get("shadow_preclose_days") or {}
        todo = [d for d in days if d in looked and not looked[d].get("final_ts")]
        if not todo:
            return
        rows = self._get("shadow_preclose") or {}
        plans = self.plans(list(self.PRECLOSE_KINDS))
        for d in todo:
            try:
                sigs = equity.signals_for(prepared, d, plans, port)
            except Exception as e:
                log.warning("Atlas pre-close shadow card, the day's signals %s: %s", d, e)
                continue
            got = set()
            for kind, sym, stop, ceiling, order in sigs:
                k = f"{kind}:{sym}:{d}"
                got.add(k)
                p = prepared.get(sym)
                i = p and p["index"].get(d)
                r = rows.setdefault(k, {"day": d, "kind": kind, "symbol": sym, "prov": False})
                r.update(final=True, close=i is not None and round(p["c"][i], 4) or None, stop_final=round(stop, 2),
                         order_final=order, vol_day=i is not None and p["v"][i] or None)
            for k, r in rows.items():
                if r["day"] == d and k not in got:
                    r["final"] = False
            looked[d]["final_ts"] = time.time()
        self._set("shadow_preclose", rows)
        self._set("shadow_preclose_days", looked)

    def run_audit(self, now=None):
        """The audit of every calculation (equity.audit_trades), on the server's own data: the backtest of the
        system's rules over all the history, and the simulation as it ran; and the two set side by side over
        the simulation's days (the same rules on the same days: a large gap says something differs between
        the backtest and the simulation as it runs). Kept, and shown in the settings."""
        now = now or time.time()
        with self.eq.lock:
            prepared = self.eq.prepared
        if not prepared.get("SPY"):
            raise ValueError("אין עדיין נתוני מניות")
        plans, port = self.plans(), self.port()
        r = equity.portfolio(prepared, plans, port)
        bt = equity.audit_trades(prepared, r["trades"], plans, port, r["curve"])
        bt.update(stats={k: r["stats"].get(k) for k in ("trades", "win_rate", "avg_win", "avg_loss", "profit_factor", "pnl", "max_drawdown")},
                  first=r["curve"][0][0] if r["curve"] else None, last=r["curve"][-1][0] if r["curve"] else None)
        book = self.paper_book() or {}
        sim = None
        if book.get("trades") or book.get("open"):
            started = book.get("started") or ""
            curve = [x for x in book.get("curve", []) if x[0] >= started]
            sim = equity.audit_trades(prepared, list(book.get("trades", [])), plans, port, curve, book.get("cash"), book.get("open", []))
            closed = book.get("trades", [])
            wins = [t for t in closed if t["pnl"] > 0]
            same = [t for t in r["trades"] if t["in"] >= started]
            sim.update(started=started, closed=len(closed), win_rate=len(wins) / len(closed) if closed else None,
                       pnl=sum(t["pnl"] for t in closed),
                       backtest_same_days={"trades": len(same), "pnl": sum(t["pnl"] for t in same),
                                           "win_rate": sum(1 for t in same if t["pnl"] > 0) / len(same) if same else None},
                       in_both=len(({t["id"] for t in closed} | {t.get("id") for t in book.get("open", [])}) & {t["id"] for t in same}))
        out = {"ts": now, "backtest": bt, "sim": sim,
               "ok": not bt["problems"] and not (sim and sim["problems"])}
        self._set("audit", out)
        if not out["ok"]:
            n = len(bt["problems"]) + len((sim or {}).get("problems") or [])
            self.note("alert", "🔬 בדיקת החישובים מצאה בעיות", f"{n} ממצאים: הפירוט בהגדרות", "bad", now=now)
        return out

    def _quiet_safe(self):
        try:
            return self.why_quiet()
        except Exception as e:  # (a diagnosis never stops the page)
            log.warning("Atlas why_quiet: %s", e)
            return None

    def why_quiet(self, now=None):
        """Why no new trade came in (the owner's question of 28.10.2026), every gate between a signal and an
        entry, in order: the data (is the last day there?), the market's filter, room in the account (open
        trades against the most allowed, cash), the signals the last day gave, the ones waiting for their
        price (how far it is), the ones passed over, and, for real money, what wasn't sent and why."""
        now = now or time.time()
        with self.eq.lock:
            prepared = self.eq.prepared
        spy = prepared.get("SPY")
        book, port, plans = self.paper_book() or {}, self.port(), self.plans()
        if not spy or not book:
            return None
        last = spy["day"][-1]
        t = dt.datetime.fromtimestamp(now, NY)
        expect = t.date()
        if (t.hour, t.minute) < (16, 30):  # (today's close isn't in before the evening)
            expect -= dt.timedelta(days=1)
        while not is_trading_day(expect):
            expect -= dt.timedelta(days=1)
        si = spy["index"][last]
        s200, s50, c = spy["sma200"][si], spy["sma50"][si], spy["c"][si]
        market = equity.market_ok(spy, last, port["regime"])
        held = {x["symbol"] for x in book.get("open", [])}
        found = []
        for kind, P in plans.items():
            for sym in equity.UNIVERSE:
                p = prepared.get(sym)
                i = p and p["index"].get(last)
                if i is not None and sym not in held and equity.signal(kind, p, i, P) is not None:
                    found.append({"strategy": kind, "symbol": sym})
        pend = []
        for kind, sym, stop, *rest in book.get("pending", []):
            ceiling, order = (list(rest) + [None, None])[:2]
            q = self.quotes.get(sym)
            p = prepared.get(sym)
            price = q["price"] if q else (p["c"][-1] if p else None)
            pend.append({"strategy": kind, "symbol": sym, "order": order and order[0], "trigger": order and order[1],
                         "price": price, "ceiling": ceiling})
        entries = sorted({x["day"] for x in book.get("open", [])} | {x["in"] for x in book.get("trades", [])})
        S = self.settings()
        live = [o for o in self._get("ibkr", {"orders": {}})["orders"].values()
                if o.get("mode") == S.get("ibkr_mode") and o["status"] == "skipped" and now - o["sent"] <= 4 * 86400]
        free = int(port["max_open"]) - len(book.get("open", []))
        lsig = []
        if S.get("ibkr_on"):
            for kind, sym, stop, *rest in self.live_signals(book):
                p = prepared.get(sym)
                px = (rest[1][1] if len(rest) > 1 and rest[1] else None) or (p["c"][-1] if p else None)
                lsig.append({"strategy": kind, "symbol": sym, "price": px,
                             "one_share": bool(S.get("ibkr_mode") == "live" and px and px > S.get("live_size", 0))})
        return {"live_signals": lsig, "last_day": last, "expected_day": expect.isoformat(), "data_ok": last >= expect.isoformat(),
                "data_error": ((self.eq.status or {}).get("errors") or [None])[0], "refreshed": (self.eq.status or {}).get("refreshed"),
                "regime": port["regime"], "market_ok": market, "spy": c, "sma200": s200, "sma50": s50,
                "regime_live": self.port_live()["regime"], "market_ok_live": equity.market_ok(spy, last, self.port_live()["regime"]),
                "open": len(book.get("open", [])), "max_open": int(port["max_open"]), "free": free,
                "cash": book.get("cash"), "max_position": port["max_position"],
                "signals": found[:30], "signals_n": len(found), "pending": pend,
                "skipped": [x for x in book.get("skipped", []) if x["day"] >= (entries[-1] if entries else "")][-10:],
                "last_entry": entries[-1] if entries else None,
                "live_on": bool(S.get("ibkr_on")), "live_mode": S.get("ibkr_mode"), "live_size": S.get("live_size"),
                "live_skipped": [{k: o.get(k) for k in ("symbol", "strategy", "why", "signal_day")} for o in live][-10:]}

    # ---------- the notifications (the bell in the header): everything the system said, newest first ----------
    NOTES_KEEP = 300

    def note(self, kind, title, text="", level="info", now=None):
        """kind: trade / alert / ibkr / brain / review; level: info / good / bad."""
        with self._notes_lock:
            n = self._get("notes", [])
            n.append({"ts": now or time.time(), "kind": kind, "title": title, "text": text, "level": level})
            self._set("notes", n[-self.NOTES_KEEP:])

    def notes_view(self):
        seen = self._get("notes_seen", 0)
        n = self._get("notes", [])
        return {"items": n[-150:][::-1], "unread": sum(1 for x in n if x["ts"] > seen), "seen": seen}

    def notes_seen(self, now=None):
        """The owner opened the bell: the count goes, read or not."""
        self._set("notes_seen", now or time.time())
        return {"ok": True}

    # ---------- the mails' queue (the notifier sends them: notify.py, with atlas_mail.py's texts) ----------
    def queue_mails(self, mode, opened, closed, now=None):
        if not opened and not closed:
            return
        now = now or time.time()
        label = "כסף אמיתי" if mode == "live" else "סימולציה"
        for t in opened:
            self.note("trade", f"📈 נפתח {t['symbol']}", f"{equity.STRATEGIES.get(t['strategy'], {}).get('name', t['strategy'])} · {label}"
                      + (f" · {t['shares']} מניות ב-${t['entry']:,.2f}" if t.get("entry") and t.get("shares") else ""), now=now)
        for t in closed:
            pnl = t.get("pnl") or 0
            self.note("trade", f"{'✅' if pnl > 0 else '❌'} נסגר {t['symbol']} · {'+' if pnl >= 0 else '-'}${abs(pnl):,.2f}",
                      f"{equity.STRATEGIES.get(t['strategy'], {}).get('name', t['strategy'])} · {label}"
                      + (f" · {t['r']:+.2f}R" if t.get("r") is not None else ""), "good" if pnl > 0 else "bad", now)
        keep = ("id", "strategy", "symbol", "day", "in", "out", "entry", "exit", "stop", "stop0", "target", "shares",
                "risk_usd", "pnl", "r", "why", "days", "side", "mentor_text", "mentor_of", "mentor_sig", "mentor_part",
                "manual")
        with self._mail_lock:  # (the minute's loop adds, the mail loop takes: one at a time, nothing lost)
            q = self._get("mail_queue", [])
            his = {}
            for kind, rows in (("open", opened), ("close", closed)):
                for t in rows:
                    q.append({"kind": kind, "mode": mode, "ts": now, "trade": {k: t[k] for k in keep if k in t}})
                    if t.get("mentor_sig"):
                        his[t["mentor_sig"]] = kind
            self._set("mail_queue", q[-500:])
        if his:  # (1.530: his message's position mail is on its way: the mentor's own mail of it is not sent)
            P = self._get("mentor_pos_mail", {}) or {}
            for sig, kind in his.items():
                P.setdefault(sig, {"ts": now, "mode": mode, "kinds": []})
                if kind not in P[sig]["kinds"]:
                    P[sig]["kinds"].append(kind)
            self._set("mentor_pos_mail", dict(sorted(P.items(), key=lambda x: x[1]["ts"])[-300:]))

    def take_mails(self, kind, mode):
        """The queued mails of one kind (open / close) and mode (sim / live), removed from the queue."""
        with self._mail_lock:
            q = self._get("mail_queue", [])
            mine = [m for m in q if m["kind"] == kind and m["mode"] == mode]
            if mine:
                self._set("mail_queue", [m for m in q if not (m["kind"] == kind and m["mode"] == mode)])
        return mine

    def peek_mails(self):
        return self._get("mail_queue", [])

    def mail_status(self):
        return self._get("mail_status", {})

    def record_mail(self, trades, kind, ok, why=None):
        st = self.mail_status()
        for t in trades:
            st.setdefault(t["id"], {})[kind] = {"ts": time.time(), "ok": ok, "why": why}
        if len(st) > 3000:
            st = dict(list(st.items())[-3000:])
        self._set("mail_status", st)

    def paper_reset(self):
        with self.lock:
            self.store._x("DELETE FROM atlas_kv WHERE key = 'paper'")
        self.paper_step()

    def paper_view(self):
        """The account: its value now (open trades at the live price when there is one), the money made today,
        this week and this month, the open trades (with their charts) and the closed ones."""
        book = self.paper_book()
        if not book:
            return None
        with self.eq.lock:
            prepared = self.eq.prepared
        value_close = book["curve"][-1][1] if book["curve"] else book["cash"]
        live, opens = book["cash"], []
        for t in book["open"]:
            p = prepared.get(t["symbol"])
            q = self.quotes.get(t["symbol"])
            last = q["price"] if q else (p["c"][-1] if p else t["entry"])
            P = equity.plan_for(t["strategy"])
            out = t["shares"] * last * (1 - P["slippage"]) - equity._fee(P, t["shares"])  # (as if sold now, as the curve counts)
            live += out
            k = max(0, len(p["c"]) - 60) if p else 0
            opens.append({**{x: t[x] for x in ("strategy", "symbol", "day", "shares", "held")},
                          "id": t.get("id") or f"{t['strategy']}:{t['symbol']}:{t['day']}", "adds": t.get("adds") or [],
                          "entry": round(t["entry"], 2), "stop": round(t["stop"], 2), "stop0": round(t["stop0"], 2),
                          "target": round(t["target"], 2) if t["target"] else None, "price": last,
                          "pnl": round(out - t["entry"] * t["shares"] - t.get("fees", 0), 2), "risk_usd": round(t["risk_usd"], 2),
                          "live": bool(q), "quote_ts": q and q["ts"],
                          "chart": p and {"day": p["day"][k:], "o": p["o"][k:], "h": p["h"][k:], "l": p["l"][k:], "c": p["c"][k:]},
                          "today": q and q.get("bars")})
        curve = book["curve"]

        def since(days):
            if not curve:
                return None
            cut = (dt.date.fromisoformat(curve[-1][0]) - dt.timedelta(days=days)).isoformat()
            base = next((v for d, v in reversed(curve) if d <= cut), book.get("start_value", curve[0][1]))
            return live - base
        prev = curve[-2][1] if len(curve) > 1 else (curve[0][1] if curve else book["cash"])
        # (today's change from yesterday's close: once the evening's step wrote today's close into the curve, its last
        # point is today's, and the base is the one before it; 07.11.2026, the audit: "today" came to ~0 every evening)
        closed_today = bool(curve) and curve[-1][0] >= dt.datetime.now(NY).date().isoformat()
        base = prev if closed_today or not any(o["live"] for o in opens) else value_close
        return {"started": book.get("started"), "last": book["last"], "cash": book["cash"], "value": live,
                "value_close": value_close, "account": self.settings()["account"],
                "today": live - base,
                "week": since(7), "month": since(30), "total": live - self.settings()["account"],
                "open_risk": sum(max(0.0, (t["entry"] - t["stop"]) * t["shares"]) for t in book["open"]),
                "exposure": sum(o["price"] * o["shares"] for o in opens),
                "open": opens, "pending": self._pending_with_live(book, prepared), "future": self.future_trades(),
                "trades": book["trades"][-500:], "curve": curve[-260:]}

    def _pending_with_live(self, book, prepared):
        """The simulation's waiting signals, each with where its real order stands (sent / open / skipped and why / not
        sent), for the button that sends it now (09.11.2026)."""
        orders = self._get("ibkr", {"orders": {}})["orders"]
        out = []
        for x in book["pending"]:
            row = self._pending(x, prepared)
            o = orders.get(f"{x[0]}:{x[1]}:{book.get('last')}")
            row["live"] = o and {"status": o["status"], "why": o.get("why"), "qty": o.get("qty"), "by": o.get("by")}
            out.append(row)
        return out

    def _send_block(self, now):
        """Why no signal at all goes to IBKR right now (None: they can), the same for every one."""
        S = self.settings()
        if not S.get("ibkr_on"):
            return "אינטראקטיב כבוי (מצב סימולציה בלבד): שום הוראה לא נשלחת"
        if self.status.get("ibkr_error") or now - (self.status.get("ibkr_ts") or 0) > self.CONNECTED_WITHIN:
            return "אין חיבור לאינטראקטיב: תישלח ברגע שהחיבור יחזור"
        return None

    FUTURE_EXTRA = 12  # real money's own signals beyond its room, listed held (best first)

    def future_trades(self, now=None):
        """The future trades (the owner, 09.11.2026: "as in Polymarket: a strategy is in the simulation, in real money or
        in both; a signal goes at once where its strategy is; one with a problem stays in the table of the future trades,
        with why"): every signal for the next session, once, with where it stands in the simulation and with real money.
        [{..._pending's fields, "key", "lanes": {"sim", "live"}, "sim": {"status", "why"}, "live": {"status", "why", ...}}]
        live status: off (its strategy isn't in real money) · queued (goes at the next pass) · approval · declined · held
        (why: the connection, a limit, the open passed...) · sent (waits at IBKR) · open · closed · skipped (why)."""
        now = now or time.time()
        book = self.paper_book() or {}
        if not book.get("last"):
            return []
        with self.eq.lock:
            prepared = self.eq.prepared
        S, L = self.settings(), self.lanes()
        st = self._get("ibkr", {"orders": {}})
        orders, holds = st["orders"], st.get("held") or {}
        mode = S.get("ibkr_mode", "paper")
        block = self._send_block(now)
        fresh = self._signals_fresh(book, now)
        auto = S.get("ibkr_auto", True)
        today = dt.datetime.fromtimestamp(now, NY).date().isoformat()
        sim_in = {(t.get("strategy"), t.get("symbol")): t for t in book.get("open", []) if t.get("day") == today}
        cands = self.live_signals(book)
        beyond, have, most = getattr(self, "_beyond_room", ([], 0, 0))
        rows, seen = [], set()
        WAIT = {"stop": "ממתינה לפריצה", "limit": "ממתינה לירידה", None: "נכנסת בפתיחה"}

        in_cands, in_beyond = {(x[0], x[1]) for x in cands}, {(x[0], x[1]) for x in beyond}

        def add(x, in_sim):
            kind, sym = x[0], x[1]
            if (kind, sym) in seen:
                return
            seen.add((kind, sym))
            key = f"{kind}:{sym}:{book['last']}"
            row = self._pending(x, prepared)
            lanes = {"sim": L["sim"].get(kind, "out"), "live": L["live"].get(kind, "out")}
            t = sim_in.get((kind, sym))
            last_day = " · יום שני ואחרון" if len(x) > 5 and x[5] == equity.CARRIED else ""  # (a limit's second session)
            sim = ({"status": "waiting", "why": WAIT.get(row["order"], WAIT[None]) + last_day} if in_sim
                   else {"status": "in", "why": f"נכנסה בסימולציה ב-${t['entry']:,.2f}"} if t
                   else {"status": "off", "why": "האסטרטגיה לא בסימולציה"} if lanes["sim"] != "on"
                   else {"status": "full", "why": "אין מקום בסימולציה (התיק שלה מלא)"})
            o = orders.get(key)
            if o and o.get("mode", "paper") == mode:
                live = {"status": o["status"], "why": o.get("why"), "qty": o.get("qty"), "filled": o.get("filled"),
                        "by": o.get("by"), "sent_ts": o.get("sent"), "entry": o.get("entry")}
            elif lanes["live"] != "on":
                live = {"status": "off", "why": "האסטרטגיה לא במסחר חי"}
            elif key in (st.get("dismissed") or []):
                live = {"status": "removed", "why": "הסרת את האות: לא יישלח לבד"}
            elif key in holds:
                live = {"status": "held", "why": holds[key]["why"]}
            elif (kind, sym) in in_beyond and (kind, sym) not in in_cands:
                live = {"status": "held", "why": f"אין מקום בחשבון: כבר {have} טריידים של אטלס (המגבלה {most})"}
            elif (kind, sym) not in in_cands:
                live = {"status": "held", "why": "כבר יש בחשבון טרייד או הוראה במניה הזאת"}
            elif block:
                live = {"status": "held", "why": block}
            elif not auto and key in (st.get("declined") or []):
                live = {"status": "declined", "why": "דילגת על האות הזה"}
            elif not auto and key not in (st.get("approved") or []):
                live = {"status": "approval", "why": "ממתינה לאישור שלך (מצב באישור)"}
            elif not fresh:
                live = {"status": "queued", "why": "תישלח כשיגיעו נתוני הסגירה של היום"}
            else:
                live = {"status": "queued", "why": "תישלח לאינטראקטיב בפנייה הבאה (תוך דקה)"}
            est = row["ceiling"] or row["est_entry"]  # (as the order is sized when sent: at its ceiling, else its price)
            qty, pst, target = self._live_plan(kind, est, x[2], S)
            if o:
                qty, pst, target = o.get("filled") or o.get("qty") or qty, o.get("stop", pst), o.get("target") or target
            plan = {"qty": int(qty or 0), "stop": round(pst, 2), "target": target and round(target, 2),
                    "size": est and round((qty or 0) * est, 2), "max_loss": est and round(max(0.0, est - pst) * (qty or 0), 2),
                    "max_profit": target and est and round((target - est) * (qty or 0), 2)}
            carried = (len(x) > 5 and x[5] == equity.CARRIED) or bool(o and o.get("carried"))
            rows.append({**row, "key": key, "lanes": lanes, "sim": sim, "live": live, "plan": plan,
                         "life": self.entry_life(row["order"], carried, live["status"] == "sent")})
        for x in book.get("pending", []):
            add(tuple(x), True)
        for x in cands:
            add(tuple(x), False)
        for x in beyond[:self.FUTURE_EXTRA]:
            add(tuple(x), False)
        return rows

    @staticmethod
    def entry_life(order, carried, sent=False):
        """How long an entry has left (the owner, 17.11.2026: "a small mark beside each trade: how many days it has
        left, what state it's in"). Every entry order is for one session; a limit (buying a dip) once gets a second
        (equity.carries); then it's cancelled and its room freed. {"text", "tip", "last"}"""
        until = " · עד 22:00 שעון וינה" if sent else ""
        if order == "limit":
            if carried:
                return {"text": "⏳ יום 2 מתוך 2 · אחרון" + until, "last": True,
                        "tip": "היום האחרון שלה: אם המחיר לא יורד אליה עד הסגירה, היא מתבטלת לגמרי ומפנה את המקום לטרייד אחר"}
            return {"text": "⏳ יום 1 מתוך 2" + until, "last": False,
                    "tip": "קנייה בירידה: מחכה למחיר עד הסגירה. לא התמלאה? מקבלת עוד יום אחד, ואז מתבטלת ומפנה את המקום"}
        if order == "stop":
            return {"text": "⏳ היום בלבד" + until, "last": True,
                    "tip": "קנייה בפריצה: תקפה עד הסגירה בלבד. פריצה באיחור של יום הפסידה בבדיקה, ולכן היא לא עוברת ליום הבא"}
        return {"text": "⏳ בפתיחה בלבד", "last": True,
                "tip": "נכנסת במחיר הפתיחה. אם לא נכנסה בפתיחה, היא נמחקת ומפנה את המקום"}

    def _closed_today(self, o, today):
        """A trade closed today: what of its result is today's (IBKR's day counts a position from the last close)."""
        pnl = o.get("pnl") or 0.0
        if o.get("entry_day") == today or o.get("exit") is None or not o.get("filled"):
            return pnl
        with self.eq.lock:
            p = self.eq.prepared.get(o["symbol"])
        if not p:
            return pnl
        prev = next((c for d, c in zip(reversed(p["day"]), reversed(p["c"])) if d < today), None)
        return (o["exit"] - prev) * o["filled"] if prev else pnl

    def _atlas_waiting(self, orders, now):
        """Atlas' real entries not in yet: each sent to IBKR and waiting there ("sent", with IBKR's own word on it), and
        each signal of a strategy in real money not sent yet ("queued": goes before the next open; "held": why not)."""
        out, seen = [], set()
        for o in orders:
            if o["status"] != "sent" or o.get("manual") or o.get("strategy") == "mentor":
                continue
            q = self.quotes.get(o["symbol"]) or {}
            kind, trig = (o.get("order") or [None, None])[:2] if o.get("order") else (None, None)
            entry = trig or o.get("ceiling")
            out.append({"key": o["key"], "symbol": o["symbol"], "strategy": o.get("strategy"), "side": "long", "qty": o.get("qty"),
                        "kind": kind or "open", "entry": entry, "stop": o.get("stop"), "target": o.get("target"), "sent": o.get("sent"),
                        "ib": o.get("ib_status"), "ib_why": o.get("ib_why"), "filled": o.get("filled") or 0, "price": q.get("price"),
                        "state": "sent"})
            seen.add(o["key"])
        for f in self.future_trades(now):
            L = f.get("live") or {}
            if f.get("key") in seen or L.get("status") not in ("queued", "held", "approval"):
                continue
            q = self.quotes.get(f["symbol"]) or {}
            out.append({"key": f.get("key"), "symbol": f["symbol"], "strategy": f.get("strategy"), "side": "long", "qty": L.get("qty") or f.get("qty"),
                        "kind": f.get("order") or "open", "entry": f.get("est_entry"), "stop": f.get("stop"), "target": f.get("est_target"),
                        "sent": None, "price": q.get("price"), "state": L["status"], "why": L.get("why")})
        return out

    def _pending(self, x, prepared):
        """A signal waiting for tomorrow's open: its stop, and the entry and target as if it opened at the
        last close (an estimate: the real ones come from the open's price)."""
        kind, sym, stop, *rest = x
        ceiling, order = (list(rest) + [None, None])[:2]
        p = prepared.get(sym)
        P = self.plans([kind]).get(kind) if kind in equity.STRATEGIES else None
        est = order[1] if order else (p["c"][-1] if p else None)
        target = est + P["rr"] * (est - stop) if est and P and P["rr"] and est > stop else None
        # (the shares and money, as the simulation will size it at that entry: the entry orders' rows, 30.10.2026)
        port = self.port()
        qty = int(min(port["account"] * port["risk_pct"] / 100 / (est - stop), port["max_position"] / est)) if est and est > stop else 0
        return {"strategy": kind, "symbol": sym, "stop": round(stop, 2), "est_entry": est and round(est, 2),
                "est_target": target and round(target, 2), "ceiling": ceiling and round(ceiling, 2),
                "order": order and order[0], "qty": qty, "size": est and round(qty * est, 2),
                "max_profit": target and round((target - est) * qty, 2), "max_loss": est and round((est - stop) * qty, 2)}

    # ---------- entering during the day, when the price says so ----------
    def intraday_entries(self, now=None, fetch=None):
        """While the market is open: each signal waiting for today enters once its entry order would
        fill on today's prices so far (5-minute bars), as the end of the day's step would have it
        (the same rules, enter_pending); entered, it's in the book and its mail goes now, not after
        the close. What isn't filled by the close is gone then (step)."""
        now = now or time.time()
        book = self.paper_book()
        if not book or not book["pending"] or not self.market_open(now):
            return []
        today = dt.datetime.fromtimestamp(now, NY).date().isoformat()
        if (book["last"] or "") >= today:
            return []  # (today was stepped already)
        fetch = fetch or self.quote
        bars = {}

        def bar_of(sym):
            if sym not in bars:
                try:
                    q = fetch(sym)
                    day = [b for b in q.get("bars") or [] if dt.datetime.fromtimestamp(b[0], NY).date().isoformat() == today]
                    bars[sym] = (day[0][1], max(b[2] for b in day), min(b[3] for b in day)) if day else None
                except Exception as e:
                    self.status["quotes_error"] = f"{sym}: {type(e).__name__}: {e}"[:160]
                    bars[sym] = None
            return bars[sym]
        with self.lock:
            entered = equity.enter_pending(book, today, self.plans(), self.port(), bar_of)
            if entered:
                book["pending"] = [tuple(x) for x in book["pending"]]
                self._set("paper", book)
                self.queue_mails("sim", entered, [])
                log.warning("Atlas: entered %s during the day", ", ".join(t["symbol"] for t in entered))
        return entered

    def intraday_stops(self, now=None):
        """While the market is open (the owner's rule): each open trade's stop rises with the prices as
        they come (today's 5-minute bars, then the price now), at the distance it started with, and
        never comes down; a price back down to the stop closes the trade there and then. (At IBKR the
        stop is the broker's own trailing stop: it moves tick by tick.)"""
        now = now or time.time()
        if not self.market_open(now):
            return []
        today = dt.datetime.fromtimestamp(now, NY).date().isoformat()
        closed = []
        with self.lock:
            book = self.paper_book()
            if not book or not book["open"] or (book["last"] or "") >= today:
                return []
            plans, still = self.plans(list(equity.STRATEGIES)), []
            for t in book["open"]:
                q = self.quotes.get(t["symbol"])
                if not q:
                    still.append(t)
                    continue
                P, dist, out = plans.get(t["strategy"]) or equity.plan_for(t["strategy"]), equity.trail_distance(t), None
                if t["day"] != today:  # (a trade in since today: its bars before the entry aren't its own)
                    for ts, o, h, lo, c in q.get("bars") or []:
                        if ts <= t.get("bar_ts", 0) or dt.datetime.fromtimestamp(ts, NY).date().isoformat() != today:
                            continue
                        if lo <= t["stop"]:
                            out = min(t["stop"], o)  # (opened under it: at that price)
                            break
                        t["best"] = max(t["best"], h)
                        t["stop"] = max(t["stop"], t["best"] - dist)
                        t["bar_ts"] = ts
                price = q["price"]
                if out is None and price <= t["stop"]:
                    out = price
                if out is None:
                    t["best"] = max(t["best"], price)
                    t["stop"] = max(t["stop"], t["best"] - dist)
                    still.append(t)
                    continue
                why = "trail" if t["stop"] > t["entry"] + 1e-9 else "breakeven" if abs(t["stop"] - t["entry"]) < 1e-9 else "stop"
                equity._close(book, t, today, out, why, P)
                closed.append(book["trades"][-1])
            book["open"] = still
            self._set("paper", book)
        if closed:
            self.queue_mails("sim", [], closed)
            log.warning("Atlas: stopped out during the day: %s", ", ".join(t["symbol"] for t in closed))
        return closed

    # ---------- live prices of the open trades ----------
    def market_open(self, now=None):
        t = dt.datetime.fromtimestamp(now or time.time(), NY)
        return in_session(t)

    def quote(self, sym, now=None):
        """A stock's price now and today's 5-minute bars: in real time from IBKR while the gateway is
        connected and has a real-time price for it (the bot's user's market data), else Yahoo's (a few
        minutes late). Which one served last is shown in the settings."""
        now = now or time.time()
        gw = self._data_gateway(now)
        if gw is not None:
            try:
                q = gw.quote(sym, now)
                if q:
                    self.status.update(quotes_source="ibkr", quotes_source_ts=now, ibkr_data_error=None)
                    return q
                self.status["ibkr_data_error"] = f"{sym}: אין מחיר בזמן אמת מאינטראקטיב"
            except Exception as e:
                self.status["ibkr_data_error"] = f"{sym}: {type(e).__name__}: {e}"[:160]
        q = dict(fetch_intraday(sym), source="yahoo")
        self.status.update(quotes_source="yahoo", quotes_source_ts=now)
        return q

    DATA_RETRY = 600  # seconds between two tries to reach the gateway for prices only

    def _data_gateway(self, now):
        """The gateway for prices: the orders' connection when it's up; with orders off, one of its own
        for prices only (nothing is sent on it), tried every DATA_RETRY seconds. Only on the server, where
        the gateway runs (FLY_APP_NAME / IBKR_HOST)."""
        from . import ibkr
        gw = self.ibkr
        if gw is not None and gw.connected():
            return gw
        if not (os.environ.get("FLY_APP_NAME") or os.environ.get("IBKR_HOST")):
            return None
        if now - self.status.get("ibkr_data_tried", 0) < self.DATA_RETRY:
            return None
        self.status["ibkr_data_tried"] = now
        try:
            with self.ib_lock:
                gw = self.ibkr = gw or ibkr.IbGateway()
                gw.connect()
            return gw
        except Exception as e:
            self.status["ibkr_data_error"] = f"החיבור לנתונים: {type(e).__name__}: {e}"[:160]
            return None

    def refresh_extended(self, now=None, fetch=None):
        """Pre-market and after-hours (the owner, 02.11.2026: "the market's still closed and there's a pre-market: show
        it, its prices and percents"): the price outside the session of every stock held, a minute apart."""
        now = now or time.time()
        fetch = fetch or fetch_extended
        acc = self.status.get("ibkr_acct") or {}
        syms = {p["symbol"] for p in acc.get("positions") or []} | {t["symbol"] for t in (self.paper_book() or {}).get("open", [])}
        ext = self.__dict__.setdefault("ext_quotes", {})
        for sym in sorted(syms):
            try:
                x = fetch(sym)
                if x:
                    ext[sym] = dict(x, session=session_of(now), read=now)
            except Exception as e:
                self.status["ext_error"] = f"{sym}: {type(e).__name__}: {e}"[:160]

    # "Today", in every part of the day (the owner, 24.11.2026, an hour before the open: the tile said +$7,613.93 for
    # the day while he was down: "align it, so Atlas gives me real figures before trading, during trading and after it").
    # The day's figure was IBKR's own at every hour, and by price against "the previous close" of whichever session
    # the source happened to show: neither carries the trading after the close, and before the open both still tell
    # yesterday's day. One rule now, by the clock (trading_day, session_of):
    #   the session (9:30-16:00): as before, IBKR's own figure for the day (it knows what was bought today);
    #   the pre-market (4:00-9:30): the pre-market price against yesterday's close (no trade yet: nothing moved);
    #   after the close (16:00-20:00): the price after the close against yesterday's close, so the day's session and
    #     what came after it together;
    #   closed (the night, the weekend): the last trading day as it ended, its after-hours included.
    # The closes are the official daily ones (day_closes), the price outside the session is ext_quotes'.
    DAY_EVERY = 600  # seconds a stock's daily closes are kept (sooner when the day that just ended is not in them yet)
    EXT_CLOSED_EVERY = 1800  # seconds between reads of the last price outside the session while the market is closed

    def refresh_day_closes(self, now=None, fetch=None):
        """The official closes of the last days of every stock held or in the simulation: the base of "today" outside
        the session, and the day's own close once it ended."""
        now = now or time.time()
        fetch = fetch or fetch_day_closes
        acc = self.status.get("ibkr_acct") or {}
        syms = {p["symbol"] for p in acc.get("positions") or []} | {t["symbol"] for t in (self.paper_book() or {}).get("open", [])}
        C = self.__dict__.setdefault("day_closes", {})
        day, sess = trading_day(now), session_of(now)
        for sym in sorted(syms):
            have = C.get(sym) or {}
            late = sess in ("post", "closed") and day not in (have.get("closes") or {})  # (the day ended: its close is due)
            if now - have.get("read", 0) < (60 if late else self.DAY_EVERY):
                continue
            try:
                x = fetch(sym)
                if x:
                    C[sym] = {"closes": x, "read": now}
            except Exception as e:
                self.status["day_error"] = f"{sym}: {type(e).__name__}: {e}"[:160]

    def day_price(self, sym, now):
        """A stock's price and base for "today" outside the regular session: {"price", "base", "base_day", "ext": the
        part that is the trading outside the session}, or None during the session or when the readings aren't there
        (then the figures are as they were: IBKR's)."""
        sess = session_of(now)
        closes = ((self.__dict__.get("day_closes") or {}).get(sym) or {}).get("closes") or {}
        day = trading_day(now)
        before = [d for d in closes if d < day]
        if sess == "open" or not before:
            return None
        base_day = max(before)
        base = closes[base_day]
        X = (self.__dict__.get("ext_quotes") or {}).get(sym)
        start = dt.datetime.fromisoformat(day).replace(tzinfo=NY)
        # (a trade outside the session, of this trading day: after 4:00 for the pre-market, after 16:00 for the evening)
        after = (start + dt.timedelta(hours=4 if sess == "pre" else 16)).timestamp()
        ext = X["price"] if X and after <= X.get("ts", 0) < (start + dt.timedelta(hours=28)).timestamp() else None
        if sess == "pre":
            return {"price": ext if ext is not None else base, "base": base, "base_day": base_day, "ext": ext is not None, "close": None}
        close = closes.get(day)
        if close is None:
            return None
        return {"price": ext if ext is not None else close, "base": base, "base_day": base_day, "ext": ext is not None, "close": close}

    PREV_EVERY = 3 * 3600  # seconds a stock's previous close is kept before it's read again (a new day's comes in)

    def refresh_prev_closes(self, now=None, fetch=None):
        """The previous close of every stock held (the owner, 02.11.2026: "how can there be no P&L today"): IBKR's
        price stream doesn't always carry it (after the close, or by the subscription), so it's read from Yahoo too,
        each stock every few hours, and the live book falls back on it."""
        now = now or time.time()
        fetch = fetch or fetch_prev_close
        acc = self.status.get("ibkr_acct") or {}
        P = self.__dict__.setdefault("prev_closes", {})
        for sym in sorted({p["symbol"] for p in acc.get("positions") or []}):
            if now - (P.get(sym) or {}).get("read", 0) < self.PREV_EVERY:
                continue
            try:
                x = fetch(sym)
                if x:
                    P[sym] = {"prev": x, "read": now}
            except Exception as e:
                self.status["prev_error"] = f"{sym}: {type(e).__name__}: {e}"[:160]

    def refresh_quotes(self, fetch=None):
        book = self.paper_book()
        if not book or not book["open"]:
            return
        fetch = fetch or self.quote
        for t in book["open"]:
            try:
                self.quotes[t["symbol"]] = fetch(t["symbol"])
                self.status["quotes_error"] = None
            except Exception as e:
                self.status["quotes_error"] = f"{t['symbol']}: {type(e).__name__}: {e}"[:160]

    # ---------- the brain: learning all the time ----------
    def learn_once(self, kind=None, rnd=random):
        """One try: a small change of one strategy's rules, kept if it does better on the older data and
        still makes money on the newer. Returns the record of the try."""
        with self.eq.lock:
            prepared = self.eq.prepared
        if not prepared.get("SPY"):
            return None
        kinds = [k for k, on in self.settings()["strategies"].items() if on] or list(equity.STRATEGIES)
        kind = kind or kinds[self.status["tried"] % len(kinds)]
        b = self.brain()
        mine = b.get(kind) or {}
        port = self.port()
        base = {**(mine.get("params") or {})}
        if not mine.get("old") or not mine.get("val"):  # (the strategy's starting point, once)
            r = equity.backtest(prepared, kind, {**base, **{x: port[x] for x in ("account", "risk_pct", "max_position", "max_open", "regime")}})
            mine = {"params": base, "old": r["split"]["old"], "val": r["split"]["val_stats"], "tried": 0, "kept": 0, "history": []}
        keys = [k for k in SEARCH if k in equity.DEFAULTS or k in equity.STRATEGIES[kind]["params"]]
        if kind.endswith("_id"):  # (a mid-session entry is its trigger: the brain tunes the rest, never how it enters)
            keys = [k for k in keys if k != "entry"]
        cand = dict(base)
        for k in rnd.sample(keys, rnd.choice((1, 2))):
            cand[k] = rnd.choice([v for v in SEARCH[k] if v != equity.plan_for(kind, base).get(k)] or SEARCH[k])
        r = equity.backtest(prepared, kind, {**cand, **{x: port[x] for x in ("account", "risk_pct", "max_position", "max_open", "regime")}})
        # (the locked test, r["split"]["new"], is never read here)
        old, val = r["split"]["old"], r["split"]["val_stats"]
        better = old["trades"] >= MIN_TRADES and (old["expectancy"] or 0) > (mine["old"].get("expectancy") or 0) and (old["profit_factor"] or 0) > 1
        held = ((val["trades"] or 0) >= MIN_VAL_TRADES and (val["expectancy"] or 0) > 0
                and (val["expectancy"] or 0) >= (mine["val"].get("expectancy") or 0))
        change = {k: cand[k] for k in cand if base.get(k, equity.plan_for(kind).get(k)) != cand[k]}
        rec = {"ts": time.time(), "strategy": kind, "change": change, "old": old["expectancy"], "val": val["expectancy"],
               "kept": bool(better and held), "why": "kept" if better and held else "failed_new" if better else "not_better"}
        mine["tried"] = mine.get("tried", 0) + 1
        if rec["kept"]:
            mine.update(params=cand, old=old, val=val, since=time.time())
            mine["kept"] = mine.get("kept", 0) + 1
            mine["history"] = (mine.get("history") or [])[-29:] + [rec]
            log.warning("Atlas brain: %s now %s (training %+.0f$/trade, validation %+.0f$/trade)", kind, change,
                        old["expectancy"] or 0, val["expectancy"] or 0)
            self.note("brain", f"🧠 המוח שינה את {equity.STRATEGIES[kind]['name']}",
                      ", ".join(f"{NAMES.get(k, k)} {v}" for k, v in change.items()) + f" · אימות {val['expectancy'] or 0:+.0f}$ לטרייד", "good")
        elif rec["why"] == "failed_new":
            mine["history"] = (mine.get("history") or [])[-29:] + [rec]  # (worth showing: it would have learned luck)
        b[kind] = mine
        self._set("brain", b)
        self._set("brain_v", BRAIN_VERSION)
        self.status["tried"] += 1
        return rec

    def learn_loop(self, stop):
        while not stop.is_set():
            try:
                took = 0.0
                if self.settings()["learn_on"]:
                    self.status["learning"] = True
                    began = time.time()
                    self.learn_once()
                    took = time.time() - began
                else:
                    self.status["learning"] = False
            except Exception as e:
                log.warning("Atlas brain: %s", e)
                stop.wait(30)
                took = 0.0
            stop.wait(max(LEARN_SECONDS, LEARN_LOAD * took))

    # ---------- news ----------
    def refresh_news(self, fetch=None):
        fetch = fetch or fetch_feed
        have = {n["link"]: n for n in self._get("news", [])}
        errors = []
        for source, url in FEEDS:
            try:
                for item in fetch(url):
                    if item["link"] and item["link"] not in have:
                        have[item["link"]] = {**item, "source": source}
            except Exception as e:
                errors.append(f"{source}: {type(e).__name__}")
        for n in have.values():
            n["important"] = important(n)
        news = sorted(have.values(), key=lambda n: -(n.get("ts") or 0))[:300]
        self._set("news", news)
        self.status["news_error"] = ", ".join(errors) or None
        return news

    def news_summary(self, now=None):
        """A short summary of what matters in the news for the market, every NEWS_SUMMARY_HOURS (Claude)."""
        now = now or time.time()
        last = self._get("news_summary")
        if last and now - last["ts"] < NEWS_SUMMARY_HOURS * 3600 or not os.environ.get("ANTHROPIC_API_KEY"):
            return last
        heads = [n for n in self._get("news", []) if (n.get("ts") or 0) > now - 86400 and not NOT_MARKET.search(n.get("title") or "")][:60]
        if not heads:
            return last
        text = ask_claude(
            "אתה אנליסט שוק ההון בצוות של סוחר מניות מנוסה. כתוב בעברית פשוטה, קצר וחד.",
            "הכותרות של היממה האחרונה (מקור, שעה, כותרת):\n" + "\n".join(
                f"- {n['source']} · {dt.datetime.fromtimestamp(n['ts'], NY).strftime('%H:%M') if n.get('ts') else ''} · {n['title']}" for n in heads)
            + "\n\nכתוב עד 6 נקודות: מה באמת חשוב עכשיו לשוק האמריקאי ולמה, אילו מניות או סקטורים מושפעים, "
              "ומה הסנטימנט הכללי (חיובי / שלילי / מעורב). התעלם מכותרות שלא נוגעות לשוק (כסף אישי, רכילות). בלי הקדמות.")
        out = {"ts": now, "text": text}
        self._set("news_summary", out)
        return out

    # ---------- the panel's review after each close ----------
    def daily_review(self, picture, now=None, force=False):
        now = now or time.time()
        today = dt.datetime.fromtimestamp(now, NY)
        book = self.paper_book()
        reviews = self._get("reviews", [])
        day = today.date().isoformat()
        if not force and (not is_trading_day(today.date()) or (today.hour, today.minute) < (16, 45)
                          or any(r["day"] == day for r in reviews) or not book or book["last"] != day):
            return None
        if not book:
            return None
        if not os.environ.get("ANTHROPIC_API_KEY"):
            self.status["review_error"] = "חסר ANTHROPIC_API_KEY בשרת"
            return None
        closed = [t for t in book["trades"] if t["out"] == day]
        brain_today = [h for k, b in self.brain().items() for h in (b.get("history") or []) if h["ts"] > now - 86400]
        facts = {"day": day, "market": picture, "closed_today": closed, "open": book["open"],
                 "account": {"value": book["curve"][-1][1] if book["curve"] else None, "start": self.settings()["account"]},
                 "brain_changes_today": brain_today,
                 "news": [n["title"] for n in self._get("news", []) if n.get("important")][:25]}
        text = ask_claude(
            "אתה פאנל של סוחרי מניות מהטובים בעולם (מארק מינרביני, פול טודור ג'ונס, לינדה ראשקי, לארי קונורס, "
            "קריסטיאן קולמאגי, בריאן שאנון), שמסכם יום מסחר לסוחר מנוסה. כתוב בעברית פשוטה וחדה. אל תמציא נתונים: "
            "רק מה שבעובדות.",
            json.dumps(facts, ensure_ascii=False, default=str)
            + "\n\nכתוב 4 חלקים עם כותרות: 1. מה קרה היום בשוק. 2. הטריידים של היום: מה עבד ומה לא, ולמה. "
              "3. מה המערכת למדה ומה לשנות. 4. התוכנית למחר: מה לחפש, ממה להיזהר, ובאיזה גודל מנות.",
            max_tokens=2500)
        rec = {"day": day, "ts": now, "text": text}
        self._set("reviews", (reviews + [rec])[-30:])
        self.note("review", f"🎙️ סיכום היום של הפאנל ({day})", "נכתב: בדשבורד, למטה", now=now)
        self.status["review_error"] = None
        return rec

    # ---------- IBKR: the simulation's trades as real orders in the owner's paper account ----------
    IBKR_EVERY = 60  # seconds between two looks

    # ---------- connecting again (the owner, 29.10.2026: his login on the IBKR app takes the gateway's) ----------
    # IBKR keeps one session a login: when the owner logs in on the app, the gateway's ends. The way back is the
    # gateway's: IBC (the program that logs it in) is asked to log in to IBKR again (RECONNECTACCOUNT, as
    # Ctrl-Alt-R), and if that didn't bring it back, to restart with the session's own credentials (RESTART: no
    # second approval); our side drops its connection (a stuck one too) for a new one. On the owner's button,
    # and by itself every RECONNECT_EVERY seconds while the gateway doesn't answer.
    RECONNECT_EVERY = 180

    def reconnect(self, now=None, by="owner"):
        from . import ibkr
        now = now or time.time()
        old = self.ibkr
        host, port = (old.host, old.port) if old else (ibkr.default_host(), None)
        tries = int(self.status.get("reconnect_tries") or 0)
        # (by itself: only "connect again", never a restart: since 09.11.2026 every login of the gateway's user waits for the
        # owner's approval on the IBKR app, and a restart every few minutes sent him a notification each time and cut off
        # the one he was approving. The owner's own button still tries a restart every other click.)
        cmd = "RESTART" if tries % 2 and by != "auto" else "RECONNECTACCOUNT"
        # (1.487; the owner, 30.11.2026: "it is still not connected ... a mechanism from what we have that works smoothly; I
        # have no problem approving in the app". The gateway's log that day: up and logged out (another session, the owner's
        # app, took the login), it answers RECONNECTACCOUNT with "Main window already found" and RESTART with "Waiting for
        # config dialog" for ever ("RESTART already in progress" after): neither logs in. What does is a cold start of its
        # machine (a fresh login: one approval on the app), which the watch workflow does (ibgw-watch.yml, "refused" for
        # APPROVE_WAIT or more). Here, by itself, nothing in the meantime: no command that could cut off an approval.)
        refused = self.status.get("ibkr_down_kind") == "refused"
        try:
            answer, sent = ibkr.gateway_command(host, cmd), True
        except Exception as e:
            answer, sent = f"{type(e).__name__}: {e}", False
        self.ibkr = ibkr.IbGateway(host, port)
        for g in (old, self._data_gw):
            if g is not None:
                threading.Thread(target=g.close, daemon=True, name="ibkr-close").start()
        self._data_gw = None
        rec = {"ts": now, "by": by, "cmd": cmd, "sent": sent, "answer": answer[:200], "try": tries + 1}
        self.status.update(reconnect_tries=tries + 1, reconnect=rec, ibkr_tried=0)  # (the next minute's look connects)
        log.info("Atlas reconnect (%s): %s %s", by, cmd, "sent" if sent else answer)
        return rec

    def clear_alerts(self, now=None):
        """The owner read the failures and deleted them (07.11.2026: "I press delete and the list stays"): they leave the
        list for good (kept in a log), and a connection that is still down is not said again until it came back and fell
        again: the pill at the top says "not connected" meanwhile. (The list was hidden by a time only: the connection's
        failure, counted again every minute while down, came straight back.)"""
        now = now or time.time()
        alerts = self._get("ibkr_alerts", [])
        if alerts:
            self._set("ibkr_alerts_log", (self._get("ibkr_alerts_log", []) + alerts)[-300:])
        self._set("ibkr_alerts", [])
        self._set("ibkr_alerts_cleared", now)
        if self.status.get("ibkr_down_since"):
            self.status["connect_muted"] = True
        return True

    def data_gateway(self):
        """The live lab's market data (the scanner, minute bars) on a connection of its own (the next client id):
        its requests take minutes in the session and, on the orders' connection, stood in front of reading the
        orders, which then timed out (the owner's alert mails of 30.10.2026). No orders go through it."""
        from . import ibkr
        main = self.ibkr
        if main is None or not isinstance(main, ibkr.IbGateway):
            return main  # (none, or one given from outside (a test's): it serves the data too)
        g = self._data_gw
        if g is None or (g.host, g.port) != (main.host, main.port):
            g = self._data_gw = ibkr.IbGateway(main.host, main.port, client_id=ibkr.CLIENT_ID + 1)
        return g

    RECONNECT_FAST = 4  # tries by itself every RECONNECT_EVERY, then every RECONNECT_SLOW
    APPROVE_WAIT = 1200  # (1.487) logged out this long: the watch starts the gateway's machine cold (ibgw-watch.yml)
    RECONNECT_SLOW = 900

    def _auto_reconnect(self, now):
        """While the gateway doesn't answer: connect again by itself, every RECONNECT_EVERY for the first RECONNECT_FAST
        tries, then every RECONNECT_SLOW (07.11.2026: a restart every few minutes for an hour and more can cut off a
        login that waits for the owner's approval on the IBKR app; the owner's button is never held back)."""
        since = self.status.get("ibkr_down_since")
        last = (self.status.get("reconnect") or {}).get("ts") or 0
        tries = int(self.status.get("reconnect_tries") or 0)
        gap = self.RECONNECT_EVERY if tries < self.RECONNECT_FAST else self.RECONNECT_SLOW
        if self.status.get("ibkr_down_kind") == "refused" and self.settings().get("ibkr_mode") == "live":
            return False  # (logged out, or a login waiting for the owner's approval: the watch's cold start, see reconnect)
        if (self.settings().get("ibkr_on") and since and now - since >= self.RECONNECT_EVERY
                and now - last >= gap):
            self.reconnect(now, by="auto")
            return True
        return False

    # ---------- what went wrong with IBKR: said at once (the hub, a popup, a mail), with where ----------
    ALERT_REPEAT = 1800  # the same failure again within this: counted, not said again
    DOWN_GRACE = 240  # seconds the gateway may not answer (a restart) before it is an alert
    ORDERS_SLOW = 180  # seconds reading the orders may time out (the gateway busy) before it is an alert

    def ibkr_alert(self, where, what, symbol=None, now=None, key=None, mail=True):
        """A failure with IBKR: on the page at once; by mail unless mail=False. key: what makes two of them the same
        failure (by default its text; 07.11.2026: the connection's text carried its minutes, "already N minutes", so each
        minute was a new failure and a new mail). True when a mail went into the queue now (once a failure: one that
        began unmailed, out of trading hours, is mailed when it is still there once they begin)."""
        now = now or time.time()
        self.status["ibkr_error"] = f"{where}{' · ' + symbol if symbol else ''}: {what}"[:300]
        alerts = self._get("ibkr_alerts", [])
        same = (lambda a: a.get("key") == key) if key else (lambda a: a["what"] == what)
        last = next((a for a in reversed(alerts) if a["where"] == where and a.get("symbol") == symbol and same(a)), None)
        queued = False
        if last and now - last["ts"] < self.ALERT_REPEAT:
            last["n"], last["ts"], last["what"] = last.get("n", 1) + 1, now, str(what)[:400]
            a = last
        else:
            alerts.append({"ts": now, "where": where, "what": str(what)[:400], "symbol": symbol, "n": 1, "key": key,
                           "mode": self.settings().get("ibkr_mode", "paper"), "mailed": False})
            a = alerts[-1]
            self.note("alert", f"⚠️ {where}{' · ' + symbol if symbol else ''}", str(what)[:300], "bad", now)
            log.warning("IBKR failure: %s %s: %s", where, symbol or "", what)
        if mail and not a.get("mailed", True):  # (an alert from before this field: already told)
            a["mailed"] = True
            q = self._get("alert_mails", [])
            q.append({k: v for k, v in a.items() if k != "mailed"})
            self._set("alert_mails", q[-50:])
            queued = True
        self._set("ibkr_alerts", alerts[-50:])
        return queued

    def _trading_hours(self, now):
        """When a connection that's down costs something: the session, from half an hour before the open (New York, Monday
        to Friday). Outside it the stops rest at IBKR itself and nothing enters (07.11.2026: a mail a minute all weekend)."""
        t = dt.datetime.fromtimestamp(now, NY)
        return in_session(t, (9, 0))

    def _live_mail(self, o, kind, now):
        """A real-money trade at IBKR (not the paper account's: the simulation's own mails tell those) into
        the mails' queue, as the simulation's are."""
        if o.get("mode") != "live":
            return
        t = {"id": o["key"], "strategy": o["strategy"], "symbol": o["symbol"], "day": o.get("entry_day"), "in": o.get("entry_day"),
             "entry": o.get("entry"), "stop": o["stop"], "stop0": o.get("stop0", o["stop"]), "target": o.get("target"),
             "shares": o.get("filled") or o["qty"], "risk_usd": o.get("risk_usd"), "side": o.get("side") or "long"}
        if o.get("manual") and o.get("manual") != "mentor":
            t["manual"] = o["manual"]  # (the owner's own or a test: never the automatic bot's entry mail)
        his = o.get("exit_by") if kind == "close" else o.get("signal")
        if his and (o.get("manual") == "mentor" or o.get("strategy") == "mentor"):
            # (1.524, the owner, 08.12.2026: "write in the mail whether it's a long or a short, and his full message under
            #  it, so I can check everything is right"; 1.530, the owner: "שזה יהיה מחובר": his exit's close mail the
            #  same, and no mail of his message beside it: mentor_sig tells the mentor's mail it went here)
            st = self._get("mentor", {}) or {}
            m = next((x for x in reversed(st.get("msgs") or []) if x.get("id") == his), None)
            text = (m or {}).get("text") or ((st.get("signals") or {}).get(his) or {}).get("text")
            if text:
                t["mentor_text"] = text
            t["mentor_sig"] = his
            if kind == "close" and o.get("of"):
                t["mentor_part"] = True  # (a part of the lot sold: his reduce)
            if o.get("proxy"):
                t["mentor_of"] = o["proxy"].get("of")
        if kind == "open":
            self.queue_mails("live", [t], [], now)
        else:
            out = dt.datetime.fromtimestamp(now, NY).date().isoformat()
            t.update(out=out, exit=o.get("exit"), pnl=o.get("pnl"), r=o["pnl"] / o["risk_usd"] if o.get("risk_usd") else None,
                     why=o.get("why"), days=(dt.date.fromisoformat(out) - dt.date.fromisoformat(o["entry_day"])).days if o.get("entry_day") else None)
            self.queue_mails("live", [], [t], now)

    @staticmethod
    def _signals_fresh(book, now):
        """Whether the day's signals are the last close's (sent only then): after 16:00 on a weekday, today's;
        before, the weekday before. Between the close and the evening's data, yesterday's signals are a day old
        and wait (they'd go into tomorrow's open on a stale close)."""
        t = dt.datetime.fromtimestamp(now, NY)
        want = t.date()
        if not (is_trading_day(want) and (t.hour, t.minute) >= close_hm(want)):
            want = prev_trading_day(want)  # (a holiday has no close of its own: the trading day before's, 27.11.2026)
        return str(book.get("last") or "") >= want.isoformat()

    def _unfilled_why(self, o):
        """Why an entry order ended unfilled, by its session's bar (1.500; the panel of 03.12.2026: PANW, NET and ZS opened
        9-12% up, past their buy-stop's limit, and would have read "didn't reach the entry price")."""
        why = "לא הגיעה למחיר הכניסה עד הסגירה"
        try:
            kind, price = o["order"][0], float(o["order"][1])
            p = self.eq.prepared.get(o["symbol"])
            sent = dt.datetime.fromtimestamp(o["sent"], NY)
            d = sent.date()
            if not is_trading_day(d) or (sent.hour, sent.minute) >= close_hm(d):
                d = next_trading_day(d)
            if not p or d.isoformat() not in p["day"]:
                return why
            i = p["day"].index(d.isoformat())
            if kind == "stop" and p["h"][i] >= price:
                cap = o.get("ceiling")
                if cap and p["l"][i] > cap:
                    return "המניה קפצה מעל התקרה: הגיעה לטריגר אבל לא רודפים"
                return "הגיעה לטריגר ולא התמלאה (בדוק באינטראקטיב)"
            if kind == "limit" and p["l"][i] <= price:
                return "המחיר נגע בלימיט ולא התמלאה (בדוק באינטראקטיב)"
        except Exception:
            pass
        return why

    @staticmethod
    def _entry_expired(o, now):
        """An entry order's day is over (they are all for one session: the open's, a buy-stop's, a limit's): the
        close of the first session from when it was sent, and five minutes."""
        sent = dt.datetime.fromtimestamp(o["sent"], NY)
        d = sent.date()
        if not is_trading_day(d) or (sent.hour, sent.minute) >= close_hm(d):
            d = next_trading_day(d)  # (the first session after it: never a holiday's, 27.11.2026)
        h, m = close_hm(d)
        return now > dt.datetime.combine(d, dt.time(h, m), NY).timestamp() + 300

    def ibkr_tick(self, now=None, gateway=None):
        """Send the new signals (after each close, for the next open), follow the orders (fills, the
        stop moved as the simulation's, a sale at the next open when the simulation left on time) and
        record each trade beside the simulation's. Paper accounts only."""
        with self.ib_lock:
            out = self._ibkr_tick(now, gateway)
        if self.settings().get("ibkr_on") and self.ibkr is not None:
            try:
                self._burst_cancel(now or time.time(), gateway or self.ibkr)
            except Exception as e:
                log.warning("Atlas: burst_id's cancels: %s", e)
        return out

    def _ibkr_tick(self, now=None, gateway=None):
        from . import ibkr
        now = now or time.time()
        if not self.settings().get("ibkr_on"):
            return None
        gw = gateway or self.ibkr or ibkr.IbGateway()
        self.ibkr = gw
        st = self._get("ibkr", {"orders": {}})
        try:
            accounts = gw.connect()
        except Exception as e:
            # (a minute or two down is a restart's (a deploy, the gateway's own): said only if it lasts)
            since = self.status.setdefault("ibkr_down_since", now)
            what = f"{gw.host}:{gw.port}: {type(e).__name__}: {e}"
            # (is it the gateway's machine that doesn't answer, or a gateway that is up and whose API is silent: starting,
            # or its login waiting for the owner's approval? gateway_public, and the workflow that restarts the machine,
            # act on the first only. The API's own timeout says nothing: it is the same in both)
            there = (getattr(gw, "reachable", None) or (lambda: ibkr.reachable(gw.host, gw.port)))()
            self.status["ibkr_down_kind"] = "refused" if there else "unreachable"
            what += " · המכונה של ה-Gateway עונה, רק החיבור למסחר עוד לא נפתח" if there else " · המכונה של ה-Gateway לא עונה בכלל"
            if self.settings().get("ibkr_mode") == "live":  # (its login waits for the owner's approval: said)
                what += " · אם הגיעה בקשת אישור לאפליקציה של IBKR (IB Key), לאשר אותה"
            if now - since >= self.DOWN_GRACE:
                # (one mail an outage, and only when it costs something: in trading hours; the page shows it always)
                urgent = self._trading_hours(now) and not self._get("ibkr_down_mailed")
                if self.status.get("connect_muted"):  # (the owner deleted it while down: not again till it was back)
                    self.status["ibkr_error"] = f"החיבור ל-IB Gateway: {what}"[:300]
                elif self.ibkr_alert("החיבור ל-IB Gateway", what + f" (כבר {int((now - since) // 60)} דקות)", now=now,
                                   key="connect", mail=urgent):
                    self._set("ibkr_down_mailed", now)
            else:
                self.status["ibkr_error"] = f"החיבור ל-IB Gateway: {what}"[:300]
            return None
        if self._get("ibkr_down_mailed"):
            self._set("ibkr_down_mailed", None)  # (connected: the next outage may be told again)
        self.status.pop("connect_muted", None)
        self.status.pop("ibkr_down_kind", None)
        if self.status.pop("ibkr_down_since", None) and self.status.get("reconnect"):
            self.status["reconnect"] = dict(self.status["reconnect"], back=now)  # (it came back)
        self.status["reconnect_tries"] = 0
        mode = self.settings().get("ibkr_mode", "paper")
        problem = ibkr.account_problem(accounts, mode)
        if problem:
            self.ibkr_alert("החשבון", problem, now=now)
            return None
        self.status.update(ibkr_error=None, ibkr_account=accounts[0], ibkr_ts=now)
        acc = self._read_account(gw, mode, now)
        self._grow_stops(gw, st, acc, now)
        self._follow_trails(st, acc)
        book = self.paper_book()
        t = dt.datetime.fromtimestamp(now, NY)
        session = in_session(t, (9, 28))
        port, orders = self.port(), st["orders"]
        # 1. The simulation's new signals, for the next open (sent only while the market is closed:
        # an on-open order sent during the session would wait for tomorrow's).
        auto = self.settings().get("ibkr_auto", True)
        holds = {}
        if book and self._signals_fresh(book, now):
            sim_lane = self.lanes()["sim"]
            with self.eq.lock:
                prepared = self.eq.prepared
            for kind, sym, stop, *rest in self.live_signals(book):
                key = f"{kind}:{sym}:{book['last']}"
                carried = len(rest) > 2 and rest[2] == equity.CARRIED
                if key in orders or kind not in equity.STRATEGIES or key in st.get("dismissed", []):
                    continue  # (sent already, not Atlas', or removed by the owner)
                if not auto and key not in st.get("approved", []):
                    continue  # (on approval: it waits on the hub for the owner's yes)
                ceiling, order = (list(rest) + [None, None])[:2]
                if session:
                    # (the owner, 09.11.2026: "real trades don't enter though the simulation does". A signal not sent
                    # before the open, the gateway down then, is sent now: one still waiting for its price as it is (a
                    # buy-stop / a limit for the day); one the simulation already took at the open, as a limit at the
                    # price it paid. Never one the simulation let go.)
                    sim_t = next((t for t in book.get("open", []) if t.get("strategy") == kind and t.get("symbol") == sym
                                  and t.get("day") == dt.datetime.fromtimestamp(now, NY).date().isoformat()), None)
                    waiting = any(x[0] == kind and x[1] == sym for x in book.get("pending", []))
                    # (a strategy with real money only, not in the simulation: its signal goes as it is, a buy-stop /
                    # a limit for the day; one for the open waits no more, the open passed)
                    live_only = sim_lane.get(kind) != "on"
                    if not (sim_t or waiting or live_only):
                        continue
                    if order is None:
                        if not sim_t:
                            if live_only:
                                holds[key] = {"why": "הוראה לפתיחה, והפתיחה כבר עברה (לא נשלחה לפני הפתיחה)", "ts": now}
                            continue  # (at the open, and the simulation didn't take it: nothing to follow)
                        order = ("limit", float(sim_t["entry"]))
                sent = self._send_one(gw, orders, mode, port, prepared, acc, kind, sym, stop, ceiling, order, book["last"], now,
                                      intraday=session, held=holds)
                if sent and carried:
                    sent["carried"] = True  # (its second session: never a third)
            st["held"] = holds
        # 2. Where each order stands.
        # (only the orders of the account the gateway is in now: the other kind's stay as they were left)
        live = [o for o in orders.values() if o["status"] in ("sent", "open") and o.get("mode", "paper") == mode]
        if live or st.get("owner_adds") or self._tickets_waiting(st):
            try:
                known, held = gw.orders(), gw.positions()
                self.status.pop("orders_slow_since", None)
            except Exception as e:
                # (a timeout is the gateway busy a moment: said only once it lasts ORDERS_SLOW seconds)
                since = self.status.setdefault("orders_slow_since", now) if isinstance(e, TimeoutError) else now - self.ORDERS_SLOW
                if now - since >= self.ORDERS_SLOW:
                    self.ibkr_alert("קריאת מצב ההזמנות", f"{type(e).__name__}: {e}" + (f" (כבר {int((now - since) // 60)} דקות)" if now > since + self.ORDERS_SLOW else ""), now=now,
                                    key=f"orders:{type(e).__name__}", mail=self._trading_hours(now))
                known, held = None, None
            fills = {"read": False}

            def fill_of(oid):
                # (today's executions in the account: IBKR keeps them across reconnects, its list of orders doesn't)
                if not fills["read"]:
                    fills["read"] = True
                    try:
                        fills["by"] = gw.fills()
                    except Exception as e:
                        log.warning("IBKR fills: %s", e)
                        fills["by"] = None
                return None if fills["by"] is None else fills["by"].get(oid, False)
            self._owner_adds(gw, st, known, session, t, now)
            self._owner_tickets(st, known, fill_of, now)
            for o in live if known is not None else []:
                par = known.get(o["ids"]["parent"])
                if o["status"] == "open" and o.get("qty") and ((o.get("filled") or 0) > o["qty"] + 1e-6 or (o.get("filled") or 0) < 0):
                    # (1.556: a negative one too, the same old reading of the account's position: MSFT, 30.10.2026, held
                    #  "-29 shares" open for good and kept Atlas off the stock)
                    # (the repair, 09.11.2026: an order taken as filled from the stock's position in the account, which
                    # was the owner's own (his NVDA, $17,000). Its own execution decides; none: it never filled)
                    f = fill_of(o["ids"]["parent"])
                    if f:
                        o.update(filled=min(f[0], o["qty"]), entry=round(f[1], 2))
                        if o.get("stop") is not None:
                            o["risk_usd"] = round(max(0.0, (o["entry"] - o["stop"]) * side_of(o)) * o["filled"], 2)
                    elif f is False:
                        for leg in ("stop", "target"):
                            if o["ids"].get(leg):
                                try:
                                    gw.cancel(o["ids"][leg])
                                except Exception:
                                    pass
                        o.update(status="skipped", filled=0, why="לא התמלאה: המניות בחשבון הן שלך, לא של אטלס (תוקן)")
                        self.note("ibkr", f"🔧 {o['symbol']}: הפוזיציה שלך, לא של אטלס",
                                  "ההוראה של אטלס לא התמלאה, והמניות בחשבון נקנו בידך: הן חזרו לתיק הידני שלך", now=now)
                    continue
                if o["status"] == "sent":
                    o["ib_status"], o["ib_why"] = (par["status"], par.get("why") or None) if par else ("לא ידוע", None)
                    # (a part of it filled and the rest was cancelled, at the close or by a refusal: the shares that filled
                    #  are a position all the same; until 27.11.2026 such an order stayed "sent" and its shares became the
                    #  owner's, with nobody moving their stop)
                    fill = ((par["filled"], par["avg_price"]) if par and (par["status"] == "Filled"
                            or (par["status"] in ("Cancelled", "ApiCancelled", "Inactive") and par["filled"] > 0)) else None)
                    if not par:
                        f = fill_of(o["ids"]["parent"])
                        fill = f or None
                    opened = dt.datetime.combine(t.date(), dt.time(9, 30), NY).timestamp()
                    if (not fill and o.get("manual") and not o.get("order") and session and now >= opened and o.get("strategy") != "mentor"
                            and now - max(o["sent"], opened) > self.STUCK and not (par and par["filled"])):
                        # (the owner, 11.11.2026: an add at the market sat "waiting" for hours. "After half a minute that it
                        # doesn't go through: cancel it all here and back to normal": cancelled at IBKR, said, off the page)
                        for leg in ("parent", "stop", "target"):
                            if o["ids"].get(leg):
                                try:
                                    gw.cancel(o["ids"][leg])
                                except Exception:
                                    pass
                        o.update(status="skipped", cancelled=now, why=f"לא התמלאה תוך {self.STUCK} שניות: בוטלה"
                                 + f" (באינטראקטיב: {o['ib_status']}{' · ' + o['ib_why'] if o.get('ib_why') else ''})")
                        self.ibkr_alert("הוראת שוק לא התמלאה ובוטלה", o["why"], o["symbol"], now)
                        continue
                    stuck = self.EXT_STUCK if o.get("session") in ("pre", "post") else self.OPEN_STUCK
                    if (not fill and o.get("strategy") == "mentor" and o.get("limit") and not o.get("ext_cancel")
                            and now - o["sent"] > stuck and par and par["status"] not in ("Filled", "Cancelled", "ApiCancelled", "Inactive")):
                        # (1.493: the mentor's marketable limit outside the session, not filled in EXT_STUCK seconds: the
                        #  price ran from it. Cancelled at IBKR (its legs with it); what filled of it, if any, stays a
                        #  position at the next look, as every cancelled entry with a fill)
                        try:
                            gw.cancel(o["ids"]["parent"])
                        except Exception as e:
                            log.warning("IBKR cancel of the mentor's limit %s: %s", o["key"], e)
                        o["ext_cancel"] = now
                        self.ibkr_alert("כניסה של המנטור לא התמלאה ובוטלה" if o.get("session") == "open" else "כניסה של המנטור מחוץ לשעות המסחר לא התמלאה ובוטלה",
                                        f"לימיט ${o['limit']:,.2f} לא התמלא תוך {stuck // 60} דקות", o["symbol"], now)
                        continue
                    if not par:
                        # (IBKR no longer lists it: a reconnect forgets the session's finished orders. Whether it filled
                        # is its own execution's to say, never the stock's position in the account, which may be the
                        # owner's own: 09.11.2026, his NVDA was taken for Atlas's)
                        f = fill_of(o["ids"]["parent"])
                        if f:
                            fill = f
                        elif f is False and self._entry_expired(o, now):
                            o.update(status="skipped", why="לא התמלאה עד הסגירה")
                            continue
                        elif (f is None and not o.get("manual") and self._entry_expired(o, now - self.STALE_AFTER)
                              and not any(o["ids"].get(leg) in known for leg in ("stop", "target"))):
                            # (its executions can't be read, but its stop and target are gone with it: a filled one's
                            # would rest at IBKR. Not filled, and its day long over: it stops holding a trade's room)
                            o.update(status="skipped", why="לא התמלאה עד הסגירה")
                            continue
                    elif (not fill and not par["filled"] and not o.get("manual") and par["status"] not in ("Filled", "Cancelled", "ApiCancelled", "Inactive")
                          and self._entry_expired(o, now - self.STALE_AFTER)):
                        # (an entry order is for its day: one IBKR still holds working past it is cancelled there)
                        try:
                            gw.cancel(o["ids"]["parent"])
                        except Exception as e:
                            log.warning("IBKR cancel of a stale entry %s: %s", o["key"], e)
                        o.update(status="skipped", cancelled=now, why="לא התמלאה עד הסגירה")
                        self.note("ibkr", f"🧹 {o['symbol']}: הוראת כניסה שעבר זמנה בוטלה", "היא החזיקה מקום של טרייד חדש", now=now)
                        continue
                    if fill:
                        price = fill[1]
                        o.update(status="open", entry=round(price, 2), filled=min(fill[0], o.get("qty") or fill[0]),
                                 entry_day=o.get("entry_day") if o.get("manual") else
                                 t.date().isoformat() if session or t.hour >= 16 else o.get("entry_day"))
                        o["entry_day"] = o["entry_day"] or t.date().isoformat()
                        o["risk_usd"] = round(max(0.0, (price - o["stop"]) * side_of(o)) * o["filled"], 2)  # (a short's stop is above)
                        if o["ids"].get("target") and o["rr"]:
                            o["target"] = round(price + o["rr"] * (price - o["stop"]), 2)  # (from the real entry)
                            try:
                                gw.modify(o["ids"]["target"], lmtPrice=o["target"])
                            except Exception as e:
                                self.ibkr_alert("עדכון היעד אחרי הכניסה", f"{type(e).__name__}: {e}", o["symbol"], now)
                        if (o.get("strategy") == "mentor" and o.get("trail_pct")
                                and o["filled"] < (o.get("qty") or o["filled"]) - 1e-9):
                            # (1.496: part of it filled, then it ended, whoever ended it: our five minutes, or IBKR's
                            #  day at 20:00. Its stop and target on the shares that are in)
                            self.mentor.fix_stop(gw, o, known, now)
                        self._live_mail(o, "open", now)
                    elif par and par["status"] == "Inactive" and not par["filled"]:
                        # (IBKR refused it: a permission, the money, the price... said at once)
                        o.update(status="skipped", why="אינטראקטיב דחתה את ההזמנה")
                        self.ibkr_alert("אינטראקטיב דחתה הזמנת כניסה", par.get("why") or "Inactive", o["symbol"], now)
                    elif par and par["status"] in ("Cancelled", "ApiCancelled") and not par["filled"]:
                        o.update(status="skipped", why=o.get("cancel_why") or (self._unfilled_why(o) if o.get("order")
                                                        else "המניה פתחה מעל התקרה (לא רודפים)" if o["ceiling"] else par["status"]))
                    continue
                if (o.get("strategy") == "mentor" and (o.get("ids") or {}).get("exit")
                        and self.mentor.follow_exit(gw, orders, o, known, now, fill_of)):
                    continue  # (1.496: its exit cancelled or refused, the record put right; the stop never left the shares)
                if self._gone(gw, o, known, held, now):
                    continue
                for leg, why in (("stop", "stop"), ("target", "target"), ("exit", o.get("exit_why") or "time")):
                    x = known.get(o["ids"].get(leg)) if o["ids"].get(leg) else None
                    if x and x["status"] == "Filled":
                        exit_, k = x["avg_price"], side_of(o)  # (a short gains as the price falls: 1.493)
                        why = ("trail" if (o["stop"] - o["entry"]) * k > 0 else "breakeven" if abs(o["stop"] - o["entry"]) < 0.01 else "stop") if leg == "stop" else why
                        fee = 2 * max(1.0, 0.005 * o["filled"])
                        o.update(status="closed", exit=round(exit_, 2), why=why, closed=now,
                                 pnl=round((exit_ - o["entry"]) * k * o["filled"] - fee, 2))
                        self._live_mail(o, "close", now)
                        if leg != "exit":  # (the adds under its stop: their shares went with it)
                            for a in orders.values():
                                if (a is not o and a["symbol"] == o["symbol"] and a["status"] == "open" and a.get("mode", "paper") == mode
                                        and side_of(a) == k
                                        and not (a.get("ids") or {}).get("stop") and not (a.get("ids") or {}).get("exit")):
                                    a.update(status="closed", exit=round(exit_, 2), why=why, closed=now,
                                             pnl=round((exit_ - a["entry"]) * k * a["filled"] - 2 * max(1.0, 0.005 * a["filled"]), 2))
                        break
        # 3. The stop as the simulation's, and the simulation's time exits.
        if book:
            sim_open = {x.get("id"): x for x in book["open"]}
            sim_closed = {x["id"]: x for x in book["trades"][-300:]}
            for o in [x for x in orders.values() if x["status"] == "open" and x.get("mode", "paper") == mode
                      and (x.get("ids") or {}).get("stop") and x.get("strategy") != "mentor"]:  # (the mentor's: no twin)
                sid = f"{o['strategy']}:{o['symbol']}:{o.get('entry_day')}"
                s_t = sim_open.get(sid)
                try:
                    if s_t and s_t["stop"] > o["stop"] + 0.005:
                        if o.get("trail"):
                            # (IBKR trails it itself; when the simulation's stop is closer, so is the distance)
                            closer = round(s_t["best"] - s_t["stop"], 2) if s_t.get("best") else None
                            if closer and 0 < closer < o["trail"] - 0.005 and gw.modify(
                                    o["ids"]["stop"], auxPrice=closer, trailStopPrice=round(s_t["stop"], 2)):
                                o["trail"] = closer
                            o["stop"] = round(s_t["stop"], 2)
                        elif gw.modify(o["ids"]["stop"], auxPrice=round(s_t["stop"], 2)):
                            o["stop"] = round(s_t["stop"], 2)
                    elif sid in sim_closed and sim_closed[sid]["why"] in ("time", "open") and not o.get("exit_sent") and not session:
                        for leg in ("target", "stop"):
                            if o["ids"].get(leg):
                                gw.cancel(o["ids"][leg])
                        o["ids"]["exit"] = gw.sell_at_open(o["symbol"], o["filled"])
                        o["exit_sent"] = now
                except Exception as e:
                    self.ibkr_alert("ניהול טרייד פתוח (הסטופ / יציאה בזמן)", f"{type(e).__name__}: {e}", o["symbol"], now)
        if len(orders) > 400:
            for k in sorted(orders, key=lambda k: orders[k]["sent"])[:len(orders) - 400]:
                if orders[k]["status"] in ("closed", "skipped"):
                    orders.pop(k)
        self._set("ibkr", st)
        return st

    # ---------- the experiments lab (scalp.py): experiment 1, the in-play opening-range break ----------
    LAB_RETRY = 1800  # seconds between two tries of a day's recording

    def lab_due(self, now):
        """No minutes recorded yet, or a weekday's session closed (16:10 New York) and not recorded."""
        days = self.lab_bars.days()
        if not days:
            return True
        t = dt.datetime.fromtimestamp(now, NY)
        return is_trading_day(t.date()) and (t.hour, t.minute) >= (16, 10) and days[-1] < t.date().isoformat()

    def day_loss(self, now=None):
        """Today's loss limit reached for real money (the owner's live_daily_loss), counting today only: Atlas' book in the
        account today and the intraday trades closed today (livelab.Real). The reason, or None."""
        now = now or time.time()
        loss = self.settings().get("live_daily_loss") or 0
        if not loss:
            return None
        # (the limit's own reading stays as it always was, IBKR's figures by the calendar day: the page's "today by the
        #  hour" (the pre-market's move, the day that ended) is for the owner's eyes, never what holds an entry)
        L = self.live_book(now, by_hour=False)
        mine = (L or {}).get("atlas") or {}
        day = dt.datetime.fromtimestamp(now, NY).date().isoformat()
        intra = sum(o.get("pnl") or 0 for o in self._get("livelab_real", {"orders": {}})["orders"].values()
                    if o.get("day") == day and o.get("status") == "closed")
        today = (mine.get("today") or 0.0) + intra
        if today > -loss:
            return None
        if self.status.get("ibkr_loss_day") != day:
            self.status["ibkr_loss_day"] = day
            self.ibkr_alert("הפסד יומי מקסימלי", f"היום ${-today:,.2f} בהפסד בטריידים של אטלס (המגבלה ${loss:,.0f}): לא נכנסים"
                            " לטריידים חדשים היום. הפתוחים ממשיכים עם הסטופ שלהם, ומחר מתחילים מחדש.", now=now)
        return f"הגעת להפסד היומי המקסימלי (${loss:,.0f}): היום ${-today:,.2f} בהפסד. מחר מתחילים מחדש"

    def lab_tick(self, now=None, fetch=None, wait=False):
        """Records the closed days' minutes and runs the experiment again, in a thread of its own (a few
        hundred requests to the source: minutes, not the minute loop's time)."""
        now = now or time.time()
        if self._lab_busy or now - self.status.get("lab_tried", 0) < self.LAB_RETRY or not self.lab_due(now):
            return False
        self.status["lab_tried"] = now
        self._lab_busy = True

        def go():
            try:
                got = scalp.record(self.lab_bars, list(equity.UNIVERSE) + ["SPY", "QQQ"], now,
                                   fetch or scalp.fetch_minutes, pause=0 if fetch else 0.2)
                self.lab_run()
                self.status.update(lab_error=None, lab_recorded=got)
                log.warning("Atlas lab: %d days recorded, the experiment run again", len(got))
            except Exception as e:
                self.status["lab_error"] = f"{type(e).__name__}: {e}"[:300]
                log.warning("Atlas lab: %s", e)
            finally:
                self._lab_busy = False
        if wait:
            go()
        else:
            threading.Thread(target=go, daemon=True, name="atlas-lab").start()
        return True

    def lab_run(self):
        """Every variant over every recorded day, the board, the last day's scan and trades."""
        with self.eq.lock:
            prepared = self.eq.prepared
        days = self.lab_bars.days()
        atr = {}
        for d in days:  # (V7: the daily ATR as of the day before)
            for sym, p in prepared.items():
                i = p["index"].get(d)
                if i and p["atr"][i - 1]:
                    atr.setdefault(d, {})[sym] = p["atr"][i - 1]
        nr7 = {}
        for d in days:  # (V8: the stocks whose range the day before was the narrowest of 7 days)
            for sym, p in prepared.items():
                i = p["index"].get(d)
                if i and i >= 7:
                    rng = [p["h"][j] - p["l"][j] for j in range(i - 7, i)]
                    if rng[-1] <= min(rng):
                        nr7.setdefault(d, set()).add(sym)
        # (both experiments, each day's results kept: years of IBKR's minute bars run in a process of its own, only the
        # new days computed; labrun.py, 09.11.2026. Experiment 2: the index ETFs' intraday strategies, 28.10.2026)
        with self._lab_run_lock:
            out = labrun.run(self.lab_bars.folder, self.lab_bars.folder + "_cache", atr, nr7, set(equity.UNIVERSE))
        out["ts"] = time.time()
        self._set("lab", out)
        return out

    def lab_view(self):
        v = self._get("lab") or {}
        if v.get("board"):  # (a board kept from before a variant was taken down, V9: its row is left out till the next run)
            v["board"] = [r for r in v["board"] if r.get("variant") in scalp.VARIANTS]
        return dict(v, recorded=len(v.get("recorded") or []), first=(v.get("recorded") or [None])[0],
                    busy=self._lab_busy, error=self.status.get("lab_error"))

    # ---------- the streak study (streaks.py): do every strategy's wins and losses come in runs? ----------
    # Every strategy at the system's rules over the whole history (each as an account of its own, so one
    # doesn't crowd out another), every trade in R. The signal: what the trades that had already closed
    # said over the last 5 to 40 trading days (set before any data); a year of trades before a verdict.
    STREAK_LOOKBACKS = (5, 10, 20, 40)
    STREAK_NEED = 250

    def streaks_tick(self, wait=False):
        """Once a data version (new days), in a thread of its own (four backtests over the history)."""
        with self.eq.lock:
            prepared, version = self.eq.prepared, self.eq.version
        if (self._streaks_busy or not prepared.get("SPY") or self.status.get("streaks_version") == version
                or (self._get("streaks") or {}).get("version") == version):
            return False
        self._streaks_busy = True
        self.status["streaks_version"] = version  # (a failure waits for the next data, not a minute)

        def go():
            try:
                self.streaks_run(prepared, version)
                self.status["streaks_error"] = None
            except Exception as e:
                self.status["streaks_error"] = f"{type(e).__name__}: {e}"[:300]
                log.warning("Atlas streaks: %s", e)
            finally:
                self._streaks_busy = False
        if wait:
            go()
        else:
            threading.Thread(target=go, daemon=True, name="atlas-streaks").start()
        return True

    def streaks_run(self, prepared, version=None):
        index = prepared["SPY"]["index"]
        plans, port = self.plans(list(equity.STRATEGIES)), self.port()
        events = []
        for k, P in plans.items():
            for t in equity.portfolio(prepared, {k: P}, port)["trades"]:
                if t["why"] != "open" and t["r"] is not None and t["in"] in index and t["out"] in index:
                    events.append((index[t["in"]], index[t["out"]], t["r"], 1.0))
        out = streaks.study(*streaks.from_events(events), self.STREAK_LOOKBACKS, 1, self.STREAK_NEED, min_recent=5)
        out = dict(out, ts=time.time(), version=version, unit="days",
                   first=prepared["SPY"]["day"][0], last=prepared["SPY"]["day"][-1])
        self._set("streaks", out)
        return out

    # ---------- the size and the number open at once (sizing.py, the owner's questions of 29.10.2026) ----------
    # Every strategy in the simulation together, as one account of the size in the settings, over the whole
    # history; again with new data once a week, at once when the account's size, the strategies or the bound
    # change. An answer that held on the locked test becomes every strategy's (sizing_auto).
    SIZING_AGAIN = 7 * 86400

    def sizing_key(self):
        s = self.settings()
        kinds = sorted(k for k, on in s["strategies"].items() if on) or sorted(equity.STRATEGIES)
        return f"{s['account']:.0f}|{','.join(kinds)}|{s.get('sizing_dd', 20.0):g}"

    def sizing_tick(self, now=None, wait=False, apart=True):
        now = now or time.time()
        with self.eq.lock:
            prepared = self.eq.prepared
        last, key = self._get("sizing") or {}, self.sizing_key()
        tried = self.status.get("sizing_tried")  # (when, the key): a failure waits an hour before the same again
        if (self._sizing_busy or not prepared.get("SPY")
                or (last.get("key") == key and now - (last.get("ts") or 0) < self.SIZING_AGAIN)
                or (tried and tried[1] == key and 0 <= now - tried[0] < 3600)):
            return False
        self._sizing_busy = True
        self.status["sizing_tried"] = (now, key)
        s = self.settings()
        kinds = [k for k, on in s["strategies"].items() if on] or list(equity.STRATEGIES)
        plans, port = self.plans(kinds), self.port()

        def go():
            try:
                dd = (s.get("sizing_dd") or 20.0) / 100
                out = (sizing.study_apart(prepared, plans, port, dd) if apart
                       else sizing.study(prepared, plans, port, equity.portfolio, dd))
                out = dict(out, ts=now, key=key, first=prepared["SPY"]["day"][0], last=prepared["SPY"]["day"][-1])
                out["applied"] = self.sizing_apply(out)
                self._set("sizing", out)
                self.status["sizing_error"] = None
            except Exception as e:
                self.status["sizing_error"] = f"{type(e).__name__}: {e}"[:300]
                log.warning("Atlas sizing: %s", e)
            finally:
                self._sizing_busy = False
        if wait:
            go()
        else:
            threading.Thread(target=go, daemon=True, name="atlas-sizing").start()
        return True

    def sizing_apply(self, out):
        """The research's answers into the settings every strategy reads (the size, then the number open), when
        they held on the locked test and the owner leaves it to the system: what changed."""
        s = self.settings()
        if not s.get("sizing_auto", True):
            return None
        changed = {}
        A = out["size"].get("answer") if out["size"]["state"] == "found" else None
        if A:
            pos = round(A["max_position"] / 100) * 100
            if abs(s["risk_pct"] - A["risk_pct"]) > 1e-9:
                changed["risk_pct"] = (s["risk_pct"], A["risk_pct"])
                s["risk_pct"] = A["risk_pct"]
            if abs(s["max_position"] - pos) > 1:
                changed["max_position"] = (s["max_position"], pos)
                s["max_position"] = float(pos)
        B = out["slots"].get("answer") if out["slots"]["state"] == "found" else None
        if B and int(s["max_open"]) != B["max_open"]:
            changed["max_open"] = (int(s["max_open"]), B["max_open"])
            s["max_open"] = B["max_open"]
        if changed:
            self._set("settings", s)
            names = {"risk_pct": "סיכון לטרייד", "max_position": "פוזיציה מקסימלית", "max_open": "טריידים במקביל"}
            fmt = lambda k, v: f"{v:g}%" if k == "risk_pct" else f"${v:,.0f}" if k == "max_position" else f"{v}"
            self.note("sizing", "📐 המחקר עדכן את כל האסטרטגיות",
                      " · ".join(f"{names[k]}: {fmt(k, a)} ← {fmt(k, b)}" for k, (a, b) in changed.items()))
        return {k: list(v) for k, v in changed.items()} or None

    def sizing_view(self):
        v = self._get("sizing")
        if not v:
            return None
        return dict(v, busy=self._sizing_busy, error=self.status.get("sizing_error"), auto=self.settings().get("sizing_auto", True),
                    current=self.sizing_key() == v.get("key"))

    # ---------- the owner's hand on a trade (My trades' cards) ----------
    def _sim_open(self, trade_id):
        book = self.paper_book()
        t = next((x for x in (book or {}).get("open", []) if x.get("id") == trade_id), None)
        if t is None:
            raise ValueError("הטרייד הזה כבר לא פתוח בסימולציה")
        return book, t

    def _price_now(self, sym):
        q = self.quotes.get(sym)
        if q:
            return q["price"]
        with self.eq.lock:
            p = self.eq.prepared.get(sym)
        if not p:
            raise ValueError("אין מחיר עדכני למניה הזאת")
        return p["c"][-1]

    def _gateway(self):
        """The IB Gateway, connected, on a paper account; else why not (ValueError)."""
        from . import ibkr
        if not self.settings().get("ibkr_on"):
            raise ValueError("החיבור לאינטראקטיב כבוי: מדליקים אותו בטאב הזה, למטה")
        gw = self.ibkr or ibkr.IbGateway()
        self.ibkr = gw
        try:
            accounts = gw.connect()
        except Exception as e:
            raise ValueError(f"אין חיבור ל-IB Gateway: {type(e).__name__}: {e}"[:300])
        problem = ibkr.account_problem(accounts, self.settings().get("ibkr_mode", "paper"))
        if problem:
            raise ValueError(problem)
        return gw

    def _ib_qty(self, shares, price):
        """The shares to send: the simulation's on paper; on real money only live_size dollars' worth, and at least one
        share (the owner, 09.11.2026: a share dearer than a trade's amount goes as one share, not skipped)."""
        S = self.settings()
        if S.get("ibkr_mode") != "live":
            return int(shares)
        if price <= 0 or int(shares) < 1:
            raise ValueError("אין מחיר למניה")
        return live_qty(int(shares), price, S["live_size"])

    def _session(self, now):
        t = dt.datetime.fromtimestamp(now, NY)
        return in_session(t)

    def _send_bracket(self, gw, st, key, t, qty, now, why):
        """One bracket for qty shares of a simulation trade, at the market now during the session, at the
        next open otherwise; its stop and target the simulation's (the stop then follows the simulation's)."""
        mentor = self.mentor_holds(t["symbol"], orders=st["orders"])
        if mentor:  # (1.527, the chaos review)
            raise ValueError(mentor)
        entry = ("market", None) if self._session(now) else None
        trail = round(max(0.01, t.get("best", t["entry"]) - t["stop"]), 2)  # (from where the simulation's is now)
        ids = gw.place_bracket(t["symbol"], qty, None, t.get("target"), t["stop"], entry, trail=trail)
        st["orders"][key] = {"key": key, "strategy": t["strategy"], "symbol": t["symbol"], "qty": qty, "trail": trail,
                             "stop": round(t["stop"], 2), "order": None, "ceiling": None,
                             "target": t.get("target") and round(t["target"], 2), "rr": None, "ids": ids, "status": "sent",
                             "sent": now, "signal_day": t["day"], "entry_day": t["day"], "manual": why,
                             "mode": self.settings().get("ibkr_mode", "paper")}
        log.warning("IBKR (the owner's): %s %d shares (%s)", t["symbol"], qty, why)
        return st["orders"][key]

    def send_live(self, trade_id, now=None):
        """The owner: this open trade of the simulation into the IBKR paper account too, the same shares,
        stop and target (at the market now during the session, else at the next open)."""
        now = now or time.time()
        _, t = self._sim_open(trade_id)
        with self.ib_lock:
            gw = self._gateway()
            st = self._get("ibkr", {"orders": {}})
            mine = [o for o in st["orders"].values() if f"{o['strategy']}:{o['symbol']}:{o.get('entry_day')}" == trade_id
                    and o["status"] in ("sent", "open")]
            if mine:
                raise ValueError("הטרייד הזה כבר בחשבון של אינטראקטיב")
            qty = self._ib_qty(t["shares"], self._price_now(t["symbol"]))
            try:
                o = self._send_bracket(gw, st, f"manual:{trade_id}", t, qty, now, "live")
            except Exception as e:
                self.ibkr_alert("שליחה ידנית (הכנס למסחר חי)", f"{type(e).__name__}: {e}", t["symbol"], now)
                raise ValueError(f"אינטראקטיב: {type(e).__name__}: {e}"[:300])
            self._set("ibkr", st)
        return o

    def add_to(self, trade_id, pct, now=None):
        """The owner adds to an open trade of the simulation: a quarter, a half or the same again of its
        shares, at the price now, the stop and target as they are; and in the IBKR account too when the
        trade is there (a bracket of its own for the shares added)."""
        now = now or time.time()
        pct = float(pct)
        if pct not in (0.25, 0.5, 1.0):
            raise ValueError("מוסיפים 25%, 50% או 100%")
        with self.lock:
            book, t = self._sim_open(trade_id)
            P = equity.plan_for(t["strategy"])
            price = self._price_now(t["symbol"]) * (1 + P["slippage"])
            if price <= t["stop"]:
                raise ValueError("המחיר עכשיו מתחת לסטופ: לא מוסיפים")
            add = max(1, int(t["shares"] * pct))
            fee = equity._fee(P, add)
            if add * price + fee > book["cash"]:
                raise ValueError(f"אין מספיק מזומן בסימולציה (${book['cash']:,.0f})")
            book["cash"] -= add * price + fee
            t.setdefault("dist", equity.trail_distance(t))  # (the stop keeps trailing at the distance it started with)
            t["entry"] = (t["entry"] * t["shares"] + price * add) / (t["shares"] + add)
            t["shares"] += add
            t["fees"] = t.get("fees", 0) + fee
            t["risk"] = t["entry"] - t["stop"]
            t["risk_usd"] = max(0.0, t["risk"]) * t["shares"]
            t.setdefault("adds", []).append({"ts": now, "shares": add, "price": round(price, 2), "pct": pct})
            self._set("paper", book)
        live = None
        st = self._get("ibkr", {"orders": {}})
        linked = [o for o in st["orders"].values() if f"{o['strategy']}:{o['symbol']}:{o.get('entry_day')}" == trade_id
                  and o["status"] in ("sent", "open") and o.get("mode", "paper") == self.settings().get("ibkr_mode", "paper")]
        if linked:
            with self.ib_lock:
                try:
                    gw = self._gateway()
                    st = self._get("ibkr", {"orders": {}})
                    # (real money: the same share of what is in the account, not of the simulation's)
                    ib_add = max(1, int(sum(o.get("filled") or o["qty"] for o in linked) * pct)) \
                        if self.settings().get("ibkr_mode") == "live" else add
                    live = self._send_bracket(gw, st, f"add:{trade_id}:{int(now)}", t, ib_add, now, f"add {pct:.0%}")
                    self._set("ibkr", st)
                except Exception as e:
                    self.ibkr_alert("הוספה לטרייד (25/50/100%)", str(e), t["symbol"], now)
                    live = {"error": str(e)[:300]}
        return {"added": add, "price": round(price, 2), "shares": t["shares"], "entry": round(t["entry"], 2), "live": live}

    def close_live(self, symbol, now=None):
        """The owner closes a position in the account: its resting stops and targets cancelled, all its
        shares sold at the market now (at the next open outside the session); the system's trades in it
        close at that sale's price once it fills (the minute's look)."""
        now = now or time.time()
        with self.ib_lock:
            gw = self._gateway()
            mode = self.settings().get("ibkr_mode", "paper")
            try:
                done = gw.close_position(symbol, self._session(now))
            except ValueError:
                raise
            except Exception as e:
                self.ibkr_alert("סגירת פוזיציה", f"{type(e).__name__}: {e}", symbol, now)
                raise ValueError(f"אינטראקטיב: {type(e).__name__}: {e}"[:300])
            st = self._get("ibkr", {"orders": {}})
            for o in st["orders"].values():
                if o["symbol"] == symbol and o["status"] == "open" and o.get("mode", "paper") == mode:
                    o["ids"]["exit"], o["exit_sent"], o["exit_why"] = done["order"], now, "manual"
            self._set("ibkr", st)
            self._read_account(gw, mode, now)
        self.note("ibkr", f"📤 נשלחה סגירה: {symbol}", f"{done['shares']:g} מניות · {'עכשיו' if self._session(now) else 'בפתיחה'}", now=now)
        log.warning("IBKR (the owner's): close %s, %g shares", symbol, done["shares"])
        self._soon()
        return {**done, "at": "now" if self._session(now) else "open"}

    STOP_TRAILS = (1.0, 2.0, 3.0, 4.0, 5.0)  # percent: the trailing stops offered for a position without one

    def set_stop(self, symbol, kind, pct, now=None):
        """The owner puts a stop on a position that has none (his own buys, 28.10.2026): fixed, pct percent
        under the price now; or trailing pct percent (1-5) under its best price from now on. At IBKR, good
        till cancelled, on all the position's shares."""
        now = now or time.time()
        pct = float(pct)
        if kind == "trail" and pct not in self.STOP_TRAILS:
            raise ValueError("סטופ נגרר: 1%, 2%, 3%, 4% או 5%")
        if kind == "fixed" and not 0.1 <= pct <= 50:
            raise ValueError("סטופ: בין 0.1% ל-50% מתחת למחיר")
        if kind not in ("fixed", "trail"):
            raise ValueError("bad request")
        with self.ib_lock:
            gw = self._gateway()
            mode = self.settings().get("ibkr_mode", "paper")
            acc = self._read_account(gw, mode, now) or {}
            pos = next((p for p in acc.get("positions") or [] if p["symbol"] == symbol), None)
            if pos is None:
                raise ValueError(f"אין פוזיציה ב-{symbol} בחשבון")
            if pos.get("stop"):
                raise ValueError(f"כבר יש סטופ על {symbol} (${pos['stop']:,.2f})")
            q = self.quotes.get(symbol)
            price = q["price"] if q and now - q.get("ts", 0) <= 120 else pos["price"]
            short = pos["shares"] < 0  # (a short's stop: a buy above the price; 1.493)
            stop = round(price * (1 + pct / 100 if short else 1 - pct / 100), 2)
            try:
                oid = gw.place_stop(symbol, abs(pos["shares"]), stop, pct if kind == "trail" else None, **({"action": "BUY"} if short else {}))
            except Exception as e:
                self.ibkr_alert("הצבת סטופ", f"{type(e).__name__}: {e}", symbol, now)
                raise ValueError(f"אינטראקטיב: {type(e).__name__}: {e}"[:300])
            self._read_account(gw, mode, now)
            self._patch_stop(symbol, stop, {"id": oid, "mine": True, "trail": kind == "trail", "pct": pct if kind == "trail" else None})
        what = f"סטופ נגרר {pct:g}%" if kind == "trail" else f"סטופ ב-${stop:,.2f} ({pct:g}% {'מעל' if short else 'מתחת'})"
        self.note("ibkr", f"🛡️ הוצב סטופ: {symbol}", what, now=now)
        log.warning("IBKR (the owner's): stop on %s: %s", symbol, what)
        return {"order": oid, "stop": stop, "kind": kind, "pct": pct}

    def _patch_stop(self, symbol, stop, order=None):
        """The page's reading of the account takes a stop just placed or moved at once (the owner, 09.11.2026: "whatever I
        change, the bar updates at once"), not at the next reading a minute later."""
        acc = self.status.get("ibkr_acct")
        for p in (acc or {}).get("positions") or []:
            if p["symbol"] == symbol:
                p["stop"] = stop
                if order is not None:
                    p["stop_order"] = {**(p.get("stop_order") or {}), **order, "price": stop}
                elif p.get("stop_order"):
                    p["stop_order"]["price"] = stop

    def _move_own_stop(self, gw, symbol, stop, price, now):
        """The owner's own position (no Atlas order on it): its resting stop moved, when the system placed it ("apply a
        stop"); one placed in IBKR's app is that app's to move (IBKR lets a program move only its own orders)."""
        mode = self.settings().get("ibkr_mode", "paper")
        pos = next((p for p in (self._read_account(gw, mode, now) or {}).get("positions") or [] if p["symbol"] == symbol), None)
        so = (pos or {}).get("stop_order")
        if not pos or not so:
            raise ValueError(f"ל-{symbol} אין סטופ: קודם 'החל סטופ'")
        if not so.get("mine"):
            raise ValueError("הסטופ הזה הוצב באפליקציה של אינטראקטיב: אפשר להזיז אותו שם (המערכת יכולה להזיז רק סטופ שהיא הציבה)")
        before = so["price"]
        try:
            if so.get("trail"):
                pct = round(max(0.1, abs(price - stop) / price * 100), 2)  # (a short's is above the price: 1.493)
                ok = gw.modify(so["id"], trailingPercent=pct, trailStopPrice=stop)
            else:
                ok = gw.modify(so["id"], auxPrice=stop)
        except Exception as e:
            self.ibkr_alert("הזזת הסטופ", f"{type(e).__name__}: {e}", symbol, now)
            raise ValueError(f"אינטראקטיב: {type(e).__name__}: {e}"[:300])
        if not ok:
            raise ValueError("הסטופ כבר לא יושב באינטראקטיב (אולי בוצע או בוטל)")
        self._patch_stop(symbol, stop, {"pct": pct} if so.get("trail") else None)
        up = stop > before
        tight = up == (pos["shares"] > 0)  # (a short's stop tightens down)
        self.note("ibkr", f"🛡️ הסטופ {'הודק' if tight else 'הורד' if pos['shares'] > 0 else 'הורחק'}: {symbol}", f"ל-${stop:,.2f}" + (" · ממשיך להיגרר עם המניה" if so.get("trail") else ""), now=now)
        return {"stop": stop, "orders": 1, "up": up, "tight": tight}

    def tighten_stop(self, symbol, stop, now=None, book=None):
        """The owner drags a position's stop on its bar (02.11.2026: "tighten it while it keeps rising by itself"; and the
        same day: "lower it too, and it stays managed, still rising with the stock"): up or down, under the price now.
        At IBKR the resting stop moves there (a trailing one keeps trailing, at the new distance: closer when raised,
        wider when lowered); the simulation's twin takes the same stop and distance, so the brain goes on managing it
        from there: it rises by itself with every new high, at the new distance, and never comes down on its own.
        (1.493, the mentor's: a short's stop is above the price, tightened down; one trailing by a percent keeps trailing
        by the percent of the new distance. book: the tab it was dragged in, when the stock is in two books.)"""
        now = now or time.time()
        stop = round(float(stop), 2)
        q = self.quotes.get(symbol)
        price = q["price"] if q and now - q.get("ts", 0) <= 600 else None
        with self.ib_lock:
            gw = self._gateway()
            st = self._get("ibkr", {"orders": {}})
            mine = [o for o in st["orders"].values() if o["symbol"] == symbol and o["status"] == "open"
                    and (o.get("ids") or {}).get("stop")]
            if book in ("atlas", "mentor"):
                mine = [o for o in mine if (o.get("strategy") == "mentor") == (book == "mentor")]
            if len({side_of(o) for o in mine}) > 1:
                raise ValueError(f"ב-{symbol} יש לונג ושורט: מזיזים את הסטופ מהטאב של כל אחד")
            if price is None:
                mode = self.settings().get("ibkr_mode", "paper")
                pos = next((p for p in (self._read_account(gw, mode, now) or {}).get("positions") or [] if p["symbol"] == symbol), None)
                price = pos and pos["price"]
            cached = next((p for p in (self.status.get("ibkr_acct") or {}).get("positions") or [] if p["symbol"] == symbol), None)
            k = side_of(mine[0]) if mine else (-1 if cached and cached["shares"] < 0 else 1)
            if not price or (stop <= price * 1.001 if k < 0 else stop >= price * 0.999):
                raise ValueError(f"הסטופ חייב להיות {'מעל' if k < 0 else 'מתחת ל'}מחיר עכשיו (${price or 0:,.2f})")
            if stop <= 0.01:
                raise ValueError("הסטופ חייב להיות מעל $0")
            if not mine:  # (the owner's own position: its own stop)
                return self._move_own_stop(gw, symbol, stop, price, now)
            changed = []
            before = max(o["stop"] for o in mine) if k > 0 else min(o["stop"] for o in mine)
            for o in mine:
                if abs(stop - o["stop"]) < 0.005:
                    continue
                try:
                    if o.get("trail_pct"):  # (IBKR's trailing percent: the new distance as a percent, still trailing)
                        pct = round(max(0.1, abs(price - stop) / price * 100), 2)
                        ok = gw.modify(o["ids"]["stop"], trailingPercent=pct, trailStopPrice=stop)
                        if ok:
                            o["trail_pct"] = pct
                    elif o.get("trail"):
                        dist = round(max(0.01, price - stop), 2)
                        ok = gw.modify(o["ids"]["stop"], auxPrice=dist, trailStopPrice=stop)
                        if ok:
                            o["trail"] = dist
                    else:
                        ok = gw.modify(o["ids"]["stop"], auxPrice=stop)
                except Exception as e:
                    self.ibkr_alert("הידוק הסטופ", f"{type(e).__name__}: {e}", symbol, now)
                    raise ValueError(f"אינטראקטיב: {type(e).__name__}: {e}"[:300])
                if ok:
                    o.update(stop=stop, manual_stop=now)
                    changed.append(o)
            if not changed:
                raise ValueError(f"הסטופ כבר ב-${before:,.2f}")
            self._set("ibkr", st)
            self._patch_stop(symbol, stop)
        # (the twin takes it both ways: were it left higher, the live stop would be raised back to it on the next pass;
        #  the mentor's have none)
        if any(o.get("strategy") != "mentor" for o in changed):
            with self.lock:
                paper = self.paper_book()
                if paper:
                    for t in paper["open"]:
                        if t["symbol"] == symbol:
                            t["stop"] = stop
                            t["dist"] = round(max(0.01, max(t.get("best", price), price) - stop), 4)
                    self._set("paper", paper)
        up = stop > before
        tight = (stop - before) * k > 0
        self.note("ibkr", f"🛡️ הסטופ {'הודק' if tight else 'הורד' if k > 0 else 'הורחק'}: {symbol}",
                  f"ל-${stop:,.2f} · ממשיך {'לעלות' if k > 0 else 'לרדת'} לבד עם המניה", now=now)
        log.warning("IBKR (the owner's): stop of %s %s to %.2f", symbol, "tightened" if tight else "loosened", stop)
        return {"stop": stop, "orders": len(changed), "up": up, "tight": tight}

    TEST_HOLD = 25  # seconds the test share is held

    def test_round_trip(self, symbol="META", now=None, hold=None, wait=True):
        """The owner's check of the whole way (28.10.2026): one share bought at the market, sold the same way
        `hold` seconds after it filled, through the same record, mails and screens as every trade (strategy
        "test"). During the session only. Runs in the background; its steps are in status["ibkr_test"]."""
        now = now or time.time()
        symbol = (symbol or "META").upper().strip()
        if not re.fullmatch(r"[A-Z.]{1,8}", symbol):
            raise ValueError("סימבול לא תקין")
        if not self._session(now):
            raise ValueError("הבדיקה רק בשעות המסחר (9:30–16:00 שעון ניו יורק): מחוץ להן הוראת שוק לא מתבצעת")
        T = self.status.get("ibkr_test")
        if T and T.get("step") not in ("done", "error"):
            raise ValueError("בדיקה אחרת עוד רצה")
        gw = self._gateway()
        hold = self.TEST_HOLD if hold is None else hold
        T = self.status["ibkr_test"] = {"symbol": symbol, "step": "buy_sent", "started": now, "hold": hold}
        run = lambda: self._test_run(gw, symbol, T, hold)
        if wait:
            run()
        else:
            threading.Thread(target=run, daemon=True, name="ibkr-test").start()
        return T

    def _test_fill(self, gw, oid, T, limit=30):
        for _ in range(limit * 2):
            x = (gw.orders() or {}).get(oid)
            if x and x["status"] == "Filled":
                return x["avg_price"]
            if x and x["status"] in ("Cancelled", "ApiCancelled", "Inactive"):
                raise ValueError(f"אינטראקטיב: {x['status']} {x.get('why') or ''}".strip())
            time.sleep(0.5)
        raise ValueError(f"לא התמלא תוך {limit} שניות")

    def _test_run(self, gw, symbol, T, hold):
        mode = self.settings().get("ibkr_mode", "paper")
        key = f"test:{symbol}:{int(T['started'])}"
        try:
            with self.ib_lock:
                oid = gw.market(symbol, "BUY", 1)
                st = self._get("ibkr", {"orders": {}})
                st["orders"][key] = {"key": key, "strategy": "test", "symbol": symbol, "qty": 1, "stop": 0.0, "order": None,
                                     "ceiling": None, "target": None, "rr": None, "ids": {"parent": oid}, "status": "sent",
                                     "sent": time.time(), "signal_day": None, "mode": mode, "manual": "test"}
                self._set("ibkr", st)
            T.update(buy_order=oid)
            price = self._test_fill(gw, oid, T)
            now = time.time()
            with self.ib_lock:
                st = self._get("ibkr", {"orders": {}})
                o = st["orders"][key]
                if o["status"] == "sent":
                    o.update(status="open", entry=round(price, 2), filled=1, entry_day=dt.datetime.fromtimestamp(now, NY).date().isoformat())
                    self._set("ibkr", st)
                    self._live_mail(o, "open", now)
            T.update(step="holding", bought=round(price, 2), bought_at=now)
            time.sleep(hold)
            with self.ib_lock:
                sid = gw.market(symbol, "SELL", 1)
                st = self._get("ibkr", {"orders": {}})
                o = st["orders"][key]
                o["ids"]["exit"], o["exit_sent"], o["exit_why"] = sid, time.time(), "test"
                self._set("ibkr", st)
            T.update(step="sell_sent", sell_order=sid)
            exit_ = self._test_fill(gw, sid, T)
            now = time.time()
            with self.ib_lock:
                st = self._get("ibkr", {"orders": {}})
                o = st["orders"][key]
                if o["status"] == "open":
                    o.update(status="closed", exit=round(exit_, 2), why="test", closed=now,
                             pnl=round(exit_ - o["entry"] - 2 * 1.0, 2))  # (IBKR's least commission, each way)
                    self._set("ibkr", st)
                    self._live_mail(o, "close", now)
                pnl = o.get("pnl")
            T.update(step="done", sold=round(exit_, 2), sold_at=now, pnl=pnl)
            self.note("ibkr", f"✅ בדיקת מערכת: {symbol}", f"נקנתה ב-${price:,.2f}, נמכרה ב-${exit_:,.2f}", "good", now=now)
            log.warning("IBKR test: %s bought %.2f sold %.2f", symbol, price, exit_)
        except Exception as e:
            T.update(step="error", error=f"{type(e).__name__}: {e}"[:300])
            self.ibkr_alert("בדיקת מערכת (קנייה ומכירה של מניה אחת)", str(e), symbol)

    ADD_ROOM = 0.005  # an add at the market: a limit this far past the price now, never more (the owner, 11.11.2026)

    def add_live(self, symbol, pct, now=None, book=None):
        """The owner adds to a position (the owner, 11.11.2026: "growing the trade is a buy for a long and a sell for a
        short, at the market but not much past the price now; and then the trailing stop on the right quantity"): a
        quarter, a half or the same again of its shares, as a limit ADD_ROOM past the price now (filled at once at the
        market's price, never chased far), for the day; once the shares are in, the stop resting on the position (a
        trailing one keeps trailing) grows to all of them. An add on Atlas' own position is Atlas'; on his, his."""
        now = now or time.time()
        pct = float(pct)
        if pct not in (0.25, 0.5, 1.0):
            raise ValueError("מוסיפים 25%, 50% או 100%")
        with self.ib_lock:
            gw = self._gateway()
            mode = self.settings().get("ibkr_mode", "paper")
            acc = self._read_account(gw, mode, now) or {}
            pos = next((p for p in acc.get("positions") or [] if p["symbol"] == symbol), None)
            if pos is None or not pos["shares"]:
                raise ValueError(f"אין פוזיציה ב-{symbol} בחשבון")
            long = pos["shares"] > 0
            st = self._get("ibkr", {"orders": {}})
            # (whose shares: Atlas', the mentor's, the owner's. Until 27.11.2026 an add on a stock Atlas held too was all
            #  Atlas', sized by the whole position, and every stop on it grew to the whole: two stops of the whole could
            #  sell twice the shares and leave the account short. Now the book is the tab he added from; one alone: it)
            held_by = lambda men: [o for o in st["orders"].values() if o["symbol"] == symbol and o["status"] == "open"
                                   and o.get("mode", "paper") == mode and (o.get("strategy") == "mentor") == men]
            atl, men = held_by(False), held_by(True)
            n_atl = sum(o.get("filled") or o.get("qty") or 0 for o in atl)
            n_men = sum(o.get("filled") or o.get("qty") or 0 for o in men)
            n_own = max(0.0, abs(pos["shares"]) - n_atl - n_men)
            have = {"atlas": n_atl, "mentor": n_men, "manual": n_own}
            if book not in have:
                books = [k for k, v in have.items() if v >= 1]
                if len(books) != 1:
                    raise ValueError(f"ב-{symbol} יש מניות של יותר מבעלים אחד: מגדילים מהטאב של מי שהפוזיציה שלו (רובוט, מנטור או ידני)")
                book = books[0]
            if have[book] < 1:
                raise ValueError(f"אין מניות {symbol} ב{ {'atlas': 'רובוט', 'mentor': 'מנטור', 'manual': 'פוזיציות הידניות שלך'}[book] }")
            mine = [o for o in (atl if book == "atlas" else men if book == "mentor" else []) if (o.get("ids") or {}).get("stop")]
            legs = lambda os_: [i for o in os_ for leg, i in (o.get("ids") or {}).items() if leg in ("stop", "target") and i]
            whole = have[book] >= abs(pos["shares"]) - 1e-6  # (one book holds it all: the stop resting on it is its own)
            own_stop = (max if long else min)((o["stop"] for o in mine), default=None) if book != "manual" else None  # (a short's nearest is the lowest: 1.493)
            stop = (pos.get("stop") or own_stop) if whole else (own_stop if book != "manual" else pos.get("stop"))
            q = self.quotes.get(symbol)
            price = q["price"] if q and now - q.get("ts", 0) <= 120 else (pos.get("price") or self._price_now(symbol))
            if stop and (price <= stop if long else price >= stop):
                raise ValueError("המחיר עכשיו כבר בסטופ: לא מוסיפים")
            add = max(1, int(have[book] * pct))
            limit = round(price * (1 + self.ADD_ROOM) if long else price * (1 - self.ADD_ROOM), 2)
            try:
                oid = gw.add_order(symbol, "BUY" if long else "SELL", add, limit, self._session(now))
            except Exception as e:
                self.ibkr_alert("הגדלת פוזיציה (25/50/100%)", f"{type(e).__name__}: {e}", symbol, now)
                raise ValueError(f"אינטראקטיב: {type(e).__name__}: {e}"[:300])
            if stop:  # (once the new shares are in: that book's own stop on its shares, and no one else's)
                g = {"shares": abs(pos["shares"]) + add, "qty": have[book] + add, "ts": now, "long": long}
                if book == "manual":
                    g["skip"] = legs(atl + men)
                else:
                    g["only"] = legs(mine)
                st.setdefault("grow", {})[symbol] = g
            if book == "manual":  # (his own position: his shares, followed till they're in)
                st.setdefault("owner_adds", {})[f"oadd:{oid}"] = {"key": f"oadd:{oid}", "symbol": symbol, "qty": add, "sent": now,
                                                                 "parent": oid, "limit": limit, "mode": mode}
            elif mine:  # (Atlas' or the mentor's position: theirs, under its stop; the system manages them from here)
                base = max(mine, key=lambda o: o["sent"])
                key = f"add:{mode}:{symbol}:{int(now)}"
                st["orders"][key] = {"key": key, "strategy": base["strategy"], "symbol": symbol, "side": base.get("side") or "long", "qty": add, "stop": round(stop, 2),
                                     "order": None, "ceiling": None, "target": None, "rr": None, "ids": {"parent": oid},
                                     "status": "sent", "sent": now, "signal_day": base.get("signal_day"),
                                     "entry_day": dt.datetime.fromtimestamp(now, NY).date().isoformat(), "manual": f"add {pct:.0%}",
                                     "mode": mode, "limit": limit}
            self._set("ibkr", st)
        self.note("ibkr", f"📤 נשלחה הגדלה: {symbol}", f"{'+' if long else '-'}{add} מניות ({pct:.0%}) · עד ${limit:,.2f}"
                  + (f" · הסטופ יגדל ל-{have[book] + add:g} המניות" if stop else ""), now=now)
        log.warning("IBKR (the owner's): add %s %s %d at most %.2f", "BUY" if long else "SELL", symbol, add, limit)
        self._soon()
        return {"added": add, "stop": stop and round(stop, 2), "limit": limit, "at": "now" if self._session(now) else "open",
                "order": {"entry": oid}}

    STALE_AFTER = 1800  # seconds past an entry's day (its close and five minutes) before it's let go regardless

    GONE_AFTER = 300  # seconds an open trade of Atlas's is seen with no shares in the account and nothing working on it

    EXIT_LEGS = ("stop", "target", "exit")  # (an order's ids that are its own ways out)

    def _gone(self, gw, o, known, held, now):
        """An open trade of Atlas's that is no longer in the account (the owner, 18.11.2026: "it says 26 trades, I have
        only 3"): its stop filled out of IBKR's sight (a reconnect forgets the session's finished orders, so the fill
        was never read), or the owner sold it in IBKR's app. It held a trade's room for good. Seen with no position in
        the stock and none of its orders working, twice GONE_AFTER apart: closed here, at the sale's own price when
        today's executions have it, else at its stop (an estimate, said so). True when it closed it."""
        if held is None or (o.get("filled") or 0) <= 0:
            return False
        working = ("PreSubmitted", "Submitted", "PendingSubmit", "PendingCancel", "ApiPending")
        norm = lambda x: str(x).replace(" ", "-").replace(".", "-")  # (IBKR's "BRK B" is Yahoo's "BRK-B")
        if norm(o["symbol"]) in {norm(k) for k in held} or any((known.get(i) or {}).get("status") in working for leg, i in (o.get("ids") or {}).items()
                                      if leg in self.EXIT_LEGS and i):
            o.pop("gone_since", None)
            return False
        since = o.setdefault("gone_since", now)
        if now - since < self.GONE_AFTER:
            return False
        sold, k = None, side_of(o)
        try:
            # (a short went out by a buy: 1.493. 1.512: its own exit's fills first, its stop's / target's / exit's order;
            #  the day's average of every sale in the stock only when they aren't there: 04.12.2026 a mentor trade's loss
            #  was written -93.59 from another trade's sales, its own was about -15)
            fn = getattr(gw, "sells", None) or (lambda *a, **kw: {})
            side = "SLD" if k > 0 else "BOT"
            # (1.556: its exit legs only. The ids also hold IBKR's answer to the bracket ("status", "confirmed", "note"),
            #  and since 1.512 that text reached sells(only=...), whose int() failed: every such exit was booked at its stop)
            legs = [i for leg, i in (o.get("ids") or {}).items() if leg in self.EXIT_LEGS and i]
            got = {}
            if legs:
                try:
                    got = fn(side, only=legs) or {}
                except TypeError:  # (a gateway without it: a test's)
                    got = {}
            sold = {norm(s): v for s, v in got.items()}.get(norm(o["symbol"]))
            if not sold:
                got = fn(*(() if k > 0 else ("BOT",))) or {}
                sold = {norm(s): v for s, v in got.items()}.get(norm(o["symbol"]))
        except Exception as e:
            log.warning("IBKR sells: %s", e)
        exit_ = sold[1] if sold else o["stop"]
        fee = 2 * max(1.0, 0.005 * o["filled"])
        o.update(status="closed", exit=round(exit_, 2), closed=now, pnl=round((exit_ - o["entry"]) * k * o["filled"] - fee, 2),
                 why=("trail" if (exit_ - o["entry"]) * k > 0.005 else "breakeven" if abs(exit_ - o["entry"]) <= 0.005 else "stop")
                 if not sold else "manual", gone=True, estimated=not sold)
        o.pop("gone_since", None)
        for leg in ("stop", "target", "exit"):
            if (o.get("ids") or {}).get(leg):
                try:
                    gw.cancel(o["ids"][leg])
                except Exception:
                    pass
        self.note("ibkr", f"🧹 {o['symbol']}: הטרייד כבר לא בחשבון, ושוחרר המקום שלו",
                  "אין מניות שלו בחשבון ואין עליו הוראה פעילה" + ("" if sold else " · הרווח לפי הסטופ, הערכה"), now=now)
        self._live_mail(o, "close", now)
        return True

    EXT_STUCK = 300  # seconds the mentor's marketable limit outside the session may wait to fill (1.493)
    OPEN_STUCK = 120  # (1.510) and in the regular session (a limit there too: IBKR's TRAIL LIMIT child needs one)
    STUCK = 30  # seconds a market order of the owner's may wait in the session: then cancelled, and the page back as it was
    SOON = (3, 10, 25, 35)  # seconds after an order of the owner's: IBKR looked at again (its fill on the page in seconds)

    def _soon(self):
        """The owner's order is in: IBKR read again a few seconds later (the fill, the shares, the stop), not at the next
        minute's pass (11.11.2026: "it's been 'on its way' for a minute already")."""
        from . import ibkr
        if not isinstance(self.ibkr, ibkr.IbGateway):
            return  # (a gateway from outside, a test's: its own passes)

        def look():
            try:
                self.ibkr_tick()
            except Exception as e:
                log.warning("IBKR quick look: %s", e)
        for d in self.SOON:
            t = threading.Timer(d, look)
            t.daemon = True
            t.start()

    TICKET_GONE = 20 * 3600  # seconds after which an order of the owner's that IBKR no longer lists, unfilled, is gone

    @staticmethod
    def _tickets_waiting(st, mode=None):
        return [x for x in st.get("tickets") or [] if x.get("state") == "waiting" and (mode is None or x.get("mode", "paper") == mode)]

    def _owner_tickets(self, st, known, fill_of, now):
        """The owner's own orders from the ticket (the owner, 24.11.2026: "an order I gave by hand, till it fills, I want
        to see it in the table of the trades, marked as disabled, with all its data; once we're in, like all the rest"):
        each followed till IBKR says it filled (then it is a position like any other, read from the account), or that
        it is gone (cancelled, refused, or a day's order the day ended on). Read only: nothing is sent or cancelled."""
        if known is None:
            return
        for x in self._tickets_waiting(st):
            par = known.get((x.get("ids") or {}).get("parent"))
            if par:
                x["ib"], x["filled"] = par["status"], par["filled"]
                if par["status"] == "Filled" or par["filled"] >= x["qty"] - 1e-6:
                    x.update(state="filled", entry=round(par["avg_price"], 2) if par.get("avg_price") else None)
                elif par["status"] in ("Cancelled", "ApiCancelled", "Inactive") and not par["filled"]:
                    x.update(state="gone", why=par.get("why") or par["status"])
                    self.note("ibkr", f"ההוראה הידנית לא בוצעה: {x['symbol']}", f"באינטראקטיב: {par['status']}"
                              + (f" · {par['why']}" if par.get("why") else ""), "bad", now=now)
                continue
            f = fill_of((x.get("ids") or {}).get("parent"))  # (IBKR's list of orders forgets across a reconnect; its fills don't)
            if f:
                x.update(state="filled", filled=f[0], entry=round(f[1], 2))
            elif now - x["ts"] > self.TICKET_GONE:
                x.update(state="gone", why="לא התמלאה")

    def _owner_adds(self, gw, st, known, session, t, now):
        """The owner's adds to his own positions (not Atlas' orders: his shares stay his): followed as Atlas' are, the
        fill ends one, and one not filled STUCK seconds into the session is cancelled and said (11.11.2026)."""
        adds = st.get("owner_adds") or {}
        if not adds or known is None:
            return
        opened = dt.datetime.combine(t.date(), dt.time(9, 30), NY).timestamp()
        for k, a in list(adds.items()):
            par = known.get(a["parent"])
            a["ib"] = par["status"] if par else "לא ידוע"
            if par and par["status"] == "Filled":
                adds.pop(k)
            elif par and par["status"] in ("Cancelled", "ApiCancelled", "Inactive") and not par["filled"]:
                adds.pop(k)
                self.ibkr_alert("הגדלה לא בוצעה", f"באינטראקטיב: {par['status']}{' · ' + par['why'] if par.get('why') else ''}", a["symbol"], now)
            elif session and now >= opened and now - max(a["sent"], opened) > self.STUCK and not (par and par["filled"]):
                try:
                    gw.cancel(a["parent"])
                except Exception:
                    pass
                adds.pop(k)
                self.ibkr_alert("הגדלה לא התמלאה ובוטלה", f"לא התמלאה תוך {self.STUCK} שניות (באינטראקטיב: {a['ib']})", a["symbol"], now)
            elif now - a["sent"] > 3 * 86400:
                adds.pop(k)

    def _follow_trails(self, st, acc):
        """The mentor's trailing stops (1.493): IBKR moves them itself, tick by tick; each record follows where IBKR has its
        stop now (the bar, the risk, a close's "trail" read it), only ever the way it trails."""
        stops = (acc or {}).get("stops") or {}
        for o in st["orders"].values():
            if o["status"] != "open" or not o.get("trail_pct"):
                continue
            at = stops.get((o.get("ids") or {}).get("stop"))
            if at and (at - o["stop"]) * side_of(o) > 0.005:
                o["stop"] = round(at, 2)

    def _grow_stops(self, gw, st, acc, now):
        """An owner's position he added to: once the new shares are in, its stop on all of them (kept 3 days at most)."""
        for sym, g in list((st.get("grow") or {}).items()):
            pos = next((p for p in (acc or {}).get("positions") or [] if p["symbol"] == sym), None)
            if now - g["ts"] > 3 * 86400 or (acc is not None and pos is None):
                st["grow"].pop(sym, None)
            elif pos and abs(pos["shares"]) >= g["shares"] - 1e-6:
                try:
                    gw.resize_stops(sym, g.get("qty") or abs(pos["shares"]), g.get("long", pos["shares"] > 0),
                                    only=g.get("only"), skip=g.get("skip"))
                    st["grow"].pop(sym, None)
                except Exception as e:
                    self.ibkr_alert("הסטופ של פוזיציה שהוגדלה", f"{type(e).__name__}: {e}", sym, now)

    def _send_one(self, gw, orders, mode, port, prepared, acc, kind, sym, stop, ceiling, order, signal_day, now,
                  intraday=False, by="auto", held=None):
        """One of the simulation's signals as a real order: sized as real money's (live_size, live_risk), within the
        owner's limits (open trades; the day's loss for one sent during the session), with the bracket (target, the
        trailing stop). Recorded either way, with why when it wasn't sent. The order's record, or None."""
        key = f"{kind}:{sym}:{signal_day}"
        p = prepared.get(sym)
        S = self.settings()

        def skip(why):
            orders[key] = {"key": key, "strategy": kind, "symbol": sym, "qty": 0, "stop": round(stop, 2), "order": order,
                           "ceiling": ceiling and round(ceiling, 2), "target": None, "rr": None, "ids": {}, "mode": mode,
                           "status": "skipped", "sent": now, "signal_day": signal_day, "why": why, "by": by,
                           "entry_mode": entry_mode(order, intraday)}
            return orders[key]
        # (the owner's limits on the real account. The automatic pass holds the signal with why and tries again at every
        # pass while it is valid: a place freed, the day's loss a new day's (the owner, 09.11.2026: "a trade with a
        # problem stays in the table of the future trades, with why"). The owner's own button goes past the open limit.)
        guard = ((None if by == "owner" else self._live_guard(acc, orders, now))
                 or (self.day_loss(now) if intraday else None)) if mode == "live" else None
        # (1.527, the chaos review: never beside the mentor's trade in the symbol, the owner's button neither)
        guard = self.mentor_holds(sym, mode, orders) or guard
        if guard:
            if held is not None:
                held[key] = {"why": guard, "ts": now}
                return None
            return skip(guard)
        # (1.500, the panel of 03.12.2026: a limit entry never pays more than its limit, so it is sized, its stop capped and
        #  its target set from the limit, as the simulation does from its entry. Till then from the ceiling, close + 1 ATR,
        #  1.5 ATR above a pullback's limit: in 18 of 33 real orders the stop was at or above the limit, and a fill was
        #  sold again within a minute, its target below what it paid)
        est = ((order[1] if order and order[0] == "limit" else None) or ceiling or (order[1] if order else None)
               or (p["c"][-1] if p else None))
        if not est or est <= stop:
            return None
        qty = int(min(port["account"] * port["risk_pct"] / 100 / (est - stop), port["max_position"] / est))
        if mode == "live" and qty >= 1:  # (real money: only live_size dollars a trade, at least one share)
            qty = live_qty(qty, est, S["live_size"])
            risk_cap = S.get("live_risk") or 0
            if risk_cap:  # (and a loss at the stop of at most live_risk dollars: the owner's cap)
                qty = min(qty, int(risk_cap // (est - stop)))
            if qty < 1:
                return skip(f"מניה אחת מסכנת יותר מ-${S.get('live_risk') or 0:,.0f} עד הסטופ")
        if qty < 1:
            return None
        P = self.plans([kind])[kind]
        rr = P["rr"]
        if P.get("max_stop_pct") and est - stop > P["max_stop_pct"] * est:
            stop = est * (1 - P["max_stop_pct"])  # (as the simulation caps it; moved again once in)
        target = est + rr * (est - stop) if rr else None
        from .ibkr import OrderRefused
        try:
            ids = gw.place_bracket(sym, qty, ceiling, target, stop, order, trail=est - stop)
        except OrderRefused as e:
            self.ibkr_alert("אינטראקטיב סירב להזמנת כניסה", str(e), sym, now)
            return skip(f"אינטראקטיב סירב: {e}")
        except TimeoutError as e:
            # (it may have reached IBKR all the same: never sent a second time by itself; the owner sees it and decides)
            self.ibkr_alert("שליחת הזמנת כניסה", f"אינטראקטיב לא ענה בזמן: לא ידוע אם ההוראה הגיעה. בדוק באפליקציה של אינטראקטיב", sym, now)
            return skip("אינטראקטיב לא ענה בזמן: לא ידוע אם הגיעה (לא נשלחת שוב לבד, בדוק באינטראקטיב)")
        except Exception as e:
            self.ibkr_alert("שליחת הזמנת כניסה", f"{type(e).__name__}: {e}", sym, now)
            return None
        orders[key] = {"key": key, "strategy": kind, "symbol": sym, "qty": qty, "stop": round(stop, 2), "order": order,
                       "trail": round(est - stop, 2), "mode": mode, "stop0": round(stop, 2),
                       "ceiling": ceiling and round(ceiling, 2), "target": target and round(target, 2), "rr": rr,
                       "ids": ids, "status": "sent", "sent": now, "signal_day": signal_day, "by": by,
                       "intraday": bool(intraday), "entry_mode": entry_mode(order, intraday)}
        log.warning("IBKR: %s %d shares, entry %s (ceiling %s), stop %.2f%s", sym, qty, order or "at the open", ceiling, stop,
                    " (during the session)" if intraday else "")
        self.note("ibkr", f"📤 נשלח לאינטראקטיב: {sym}", f"{qty} מניות · {'כסף אמיתי' if mode == 'live' else 'Paper'} · סטופ ${stop:,.2f}"
                  + (" · בלחיצה שלך" if by == "owner" else ""), now=now)
        return orders[key]

    def send_now(self, strategy, symbol, now=None, gateway=None):
        """The owner's button (09.11.2026: "every trade waiting to enter in the simulation: a button that moves it to real
        trading, as it is: waiting, or with its order"): this signal of the simulation goes to the IBKR account now,
        as the simulation holds it (its buy-stop / limit / at the open; during the session one the simulation already
        took goes as a limit at the price it paid). Whatever lane its strategy is in. {"ok", "status", "why"}."""
        from . import ibkr
        now = now or time.time()
        S = self.settings()
        if not S.get("ibkr_on"):
            raise ValueError("אינטראקטיב כבוי בהגדרות: אין לאן לשלוח")
        book = self.paper_book() or {}
        today = dt.datetime.fromtimestamp(now, NY).date().isoformat()
        sig = next((tuple(x) for x in book.get("pending", []) if x[0] == strategy and x[1] == symbol), None)
        if not sig and book.get("last"):  # (real money's own: a strategy there and not in the simulation, or beyond its room)
            cands = self.live_signals(book) + list(getattr(self, "_beyond_room", ([],))[0])
            sig = next((tuple(x) for x in cands if x[0] == strategy and x[1] == symbol), None)
        sim_t = next((t for t in book.get("open", []) if t.get("strategy") == strategy and t.get("symbol") == symbol
                      and t.get("day") == today), None)
        if not sig and not sim_t:
            raise ValueError("הטרייד הזה כבר לא ממתין")
        t = dt.datetime.fromtimestamp(now, NY)
        session = in_session(t, (9, 28))
        if sig:
            kind, sym, stop, *rest = sig
            ceiling, order = (list(rest) + [None, None])[:2]
        else:
            kind, sym, stop, ceiling, order = strategy, symbol, float(sim_t["stop"]), None, None
        if session and order is None:
            if not sim_t:
                raise ValueError("ההוראה הזאת היא לפתיחה, והפתיחה כבר עברה")
            order = ("limit", float(sim_t["entry"]))
        with self.ib_lock:
            gw = gateway or self.ibkr or ibkr.IbGateway()
            self.ibkr = gw
            try:
                gw.connect()
            except Exception as e:
                raise ValueError(f"אין חיבור לאינטראקטיב: {type(e).__name__}") from e
            st = self._get("ibkr", {"orders": {}})
            orders = st["orders"]
            key = f"{kind}:{sym}:{book['last']}"
            if key in orders and orders[key]["status"] in ("sent", "open"):
                return {"ok": True, "status": orders[key]["status"], "why": "כבר נשלח"}
            orders.pop(key, None)  # (one skipped before: the owner's yes sends it again)
            with self.eq.lock:
                prepared = self.eq.prepared
            mode = S.get("ibkr_mode", "paper")
            acc = self.status.get("ibkr_acct")
            o = self._send_one(gw, orders, mode, self.port(), prepared, acc, kind, sym, stop, ceiling, order, book["last"], now,
                               intraday=session, by="owner")
            self._set("ibkr", st)
        if not o:
            raise ValueError("לא נשלח (אינטראקטיב דחה או שאין מחיר): הפרטים בחלון החיבור")
        return {"ok": o["status"] == "sent", "status": o["status"], "why": o.get("why")}

    def decide_signal(self, key, yes, now=None):
        """The owner, on approval: this signal of the simulation goes to the IBKR account (at the next look,
        within the minute, if the session hasn't opened yet) or not."""
        book = self.paper_book() or {}
        keys = {f"{k}:{sym}:{book.get('last')}" for k, sym, *_ in self.live_signals(book)}
        if key not in keys:
            raise ValueError("האות הזה כבר לא ממתין (הסימולציה כבר נכנסה או ויתרה)")
        with self.ib_lock:
            st = self._get("ibkr", {"orders": {}})
            for k in ("approved", "declined"):
                st[k] = [x for x in st.get(k, []) if x != key and x.rsplit(":", 1)[-1] >= str(book.get("last"))]
            st["approved" if yes else "declined"].append(key)
            self._set("ibkr", st)
        if yes:
            threading.Thread(target=self.ibkr_tick, args=(now,), daemon=True, name="atlas-ibkr-now").start()
        return {"ok": True}

    def live_signals(self, book=None):
        """The signals real money takes at the next open (the owner, 28.10.2026: Atlas' book in the account is
        its own): the simulation's own first, then the rest of the day's signals, best first, as many as the
        account's room for Atlas (its own limit, else the simulation's; its own positions and the orders on
        their way count). Not bound by the simulation's room: a full simulation no longer starves real money."""
        book = book if book is not None else (self.paper_book() or {})
        if not book.get("last"):
            return []
        with self.eq.lock:
            prepared = self.eq.prepared
        # (the strategies real money runs; the live lab's own keys are its own (livelab.py): 07.11.2026, the audit:
        # one of them on here was a KeyError in plans() that took the page and the IBKR pass down)
        on = [k for k, st in self.lanes()["live"].items() if st == "on" and k in equity.STRATEGIES]
        self._beyond_room = ([], 0, 0)
        if not prepared.get("SPY") or book["last"] not in prepared["SPY"]["index"]:
            return [tuple(x) for x in book.get("pending", []) if x[0] in on]
        S = self.settings()
        orders = self._get("ibkr", {"orders": {}})["orders"].values()
        mode = S.get("ibkr_mode", "paper")
        mine = [o for o in orders if o.get("mode", "paper") == mode and o["status"] in ("open", "sent")]
        held = {o["symbol"] for o in mine}  # (the mentor's too: never two hands on one stock)
        room = int(S.get("live_max_open") or self.port()["max_open"]) - len({o["symbol"] for o in mine if o.get("strategy") != "mentor"})
        # (real money's own market filter: the simulation's signals pass it too, and what the simulation's filter shut
        #  out, or had no room for, is found again under real money's)
        mine_port = self.port_live()
        sim = [tuple(x) for x in book.get("pending", []) if x[1] not in held and x[0] in on] \
            if equity.market_ok(prepared["SPY"], book["last"], mine_port["regime"]) else []
        sim = [x for i, x in enumerate(sim) if x[1] not in {y[1] for y in sim[:i]}]  # (one order a stock: the fresh signal first)
        rest = equity.signals_for(prepared, book["last"], self.plans(on), mine_port, held | {x[1] for x in sim}) if on else []
        keys = {f"{o['strategy']}:{o['symbol']}:{book['last']}" for o in orders}  # (already decided: keep them listed)
        out = sim + rest + self._carried_live(orders, mode, on, prepared, book["last"], held | {x[1] for x in sim + rest})
        self._beyond_room = (out[max(0, room):], len({o["symbol"] for o in mine if o.get("strategy") != "mentor"}),
                             int(S.get("live_max_open") or self.port()["max_open"]))
        return [x for x in out[:max(0, room)]] + [x for x in out[max(0, room):] if f"{x[0]}:{x[1]}:{book['last']}" in keys]

    NOT_FILLED = ("לא התמלאה עד הסגירה", "לא הגיעה למחיר הכניסה עד הסגירה",
                  "המחיר נגע בלימיט ולא התמלאה (בדוק באינטראקטיב)")

    def _carried_live(self, orders, mode, on, prepared, last, taken):
        """Real money's own limits of the session before that didn't fill: one more session each (equity.carries), as
        the simulation's; for the strategies in real money and not in the simulation, whose signals the simulation
        doesn't carry for them."""
        days = prepared["SPY"]["day"]
        i = prepared["SPY"]["index"].get(last)
        prev = days[i - 1] if i else None
        out = []
        for o in orders:
            order = o.get("order")
            if (prev and o.get("mode", "paper") == mode and o["status"] == "skipped" and o.get("signal_day") == prev
                    and o.get("why") in self.NOT_FILLED and order and order[0] == "limit" and not o.get("carried")
                    and o["strategy"] in on and o["symbol"] not in taken and not o.get("manual")):
                out.append((o["strategy"], o["symbol"], o["stop"], o.get("ceiling"), tuple(order), equity.CARRIED))
                taken = taken | {o["symbol"]}
        return out

    def proposals(self):
        """The signals for the next open real money takes (live_signals), each with what the owner decided."""
        book = self.paper_book() or {}
        st = self._get("ibkr", {"orders": {}})
        out = []
        S, port = self.settings(), self.port()
        with self.eq.lock:
            prepared = self.eq.prepared
        for kind, sym, stop, *rest in self.live_signals(book):
            key = f"{kind}:{sym}:{book.get('last')}"
            ceiling, order = (list(rest) + [None, None])[:2]
            o = st["orders"].get(key)
            # (its row, 30.10.2026: the shares, the money in, what it can make at the target and lose at the stop: the
            # order's own once sent, else as it will be sized, the way it is when sent)
            p = prepared.get(sym)
            est = (o or {}).get("entry") or ceiling or (order[1] if order else None) or (p["c"][-1] if p else None)
            qty, stp, target = (o or {}).get("filled") or (o or {}).get("qty"), (o or {}).get("stop", stop), (o or {}).get("target")
            if not o and est and est > stop and kind in equity.STRATEGIES:
                qty, stp, target = self._live_plan(kind, est, stop, S, port)
            qty = int(qty or 0)
            out.append({"key": key, "strategy": kind, "symbol": sym, "stop": round(stp, 2), "ceiling": ceiling and round(ceiling, 2),
                        "order": order, "sent": bool(o), "status": o and o["status"], "why": o and o.get("why"),
                        "sent_ts": o and o.get("sent"), "est": est and round(est, 2), "qty": qty,
                        "size": est and round(qty * est, 2), "target": target and round(target, 2),
                        "max_profit": target and est and round((target - est) * qty, 2),
                        "max_loss": est and round(max(0.0, est - stp) * qty, 2),
                        "decision": "yes" if key in st.get("approved", []) else "no" if key in st.get("declined", []) else None,
                        "held": ((st.get("held") or {}).get(key) or {}).get("why")})
        return out

    def _live_plan(self, kind, est, stop, S=None, port=None):
        """(shares, stop, target) of a signal as the IBKR account will take it at `est`: the account's sizing, on real money
        live_size dollars (at least a share) and a loss at the stop of at most live_risk; the plan's stop cap and target."""
        S, port = S or self.settings(), port or self.port()
        if not (est and est > stop and kind in equity.STRATEGIES):
            return 0, stop, None
        qty = int(min(port["account"] * port["risk_pct"] / 100 / (est - stop), port["max_position"] / est))
        if S.get("ibkr_mode") == "live" and qty >= 1:
            qty = live_qty(qty, est, S["live_size"])
            if S.get("live_risk"):
                qty = min(qty, int(S["live_risk"] // (est - stop)))
        P = self.plans([kind])[kind]
        if P.get("max_stop_pct") and est - stop > P["max_stop_pct"] * est:
            stop = est * (1 - P["max_stop_pct"])
        return qty, stop, est + P["rr"] * (est - stop) if P.get("rr") else None

    # ---------- the owner's trade ticket (ticket.py; 10.11.2026) ----------
    def ticket_info(self, symbol, side="long"):
        """The ticket's picture of a stock, fast: the technical reading of its daily chart (with the stop and target it
        suggests), the market now, its news, the deep pass if there is one (or running), and the owner's position in it."""
        symbol = ticket.clean_symbol(symbol)
        side = "short" if side == "short" else "long"
        daily = ticket.chart(symbol, "1d")
        tech = ticket.technical(daily["bars"], side)
        try:
            news = ticket.news(symbol)
        except Exception as e:
            log.warning("Ticket news %s: %s", symbol, e)
            news = []
        mk = ticket.market(self)
        an = (self.__dict__.setdefault("_analyses", {})).get((symbol, side)) or {}
        res = an.get("result") or {}
        parts = {"technical": tech and tech["score"], "market": mk and mk["score"], **(res.get("scores") or {})}
        score, verdict = ticket.combine(parts)
        acc = self.status.get("ibkr_acct") or {}
        pos = next((p for p in acc.get("positions") or [] if p["symbol"] == symbol), None)
        q = self.quotes.get(symbol)
        return {"symbol": symbol, "side": side, "name": daily.get("name"), "exchange": daily.get("exchange"),
                "price": (q or {}).get("price") or daily.get("price"), "prev_close": daily.get("prev_close"),
                "technical": tech, "market": mk, "news": news,
                "analysis": {"status": an.get("status"), "ts": an.get("ts"), "error": an.get("error"), **res},
                "parts": parts, "score": score, "verdict": verdict, "position": pos,
                "buying_power": acc.get("buying_power"), "ibkr": bool(self.settings().get("ibkr_on")),
                "mode": self.settings().get("ibkr_mode", "paper")}

    def ticket_analyze(self, symbol, side="long", again=False, asker=None, force=False, part_asker=None):
        """The deep pass on a stock (Claude with the web), in a thread: the news, four key figures, the analysts and a
        verdict, weighed with the technical reading and the market. Kept ANALYSIS_KEEP seconds; its cost counted."""
        symbol = ticket.clean_symbol(symbol)
        side = "short" if side == "short" else "long"
        if not os.environ.get("ANTHROPIC_API_KEY") and asker is None and part_asker is None:
            raise ValueError("חסר ANTHROPIC_API_KEY בשרת")
        A = self.__dict__.setdefault("_analyses", {})
        cur = A.get((symbol, side)) or {}
        # (a stock's pass is kept the whole New York day: asked again only by "analyse again"; 11.11.2026)
        if cur.get("status") == "running" or (not again and cur.get("status") == "done" and ticket.same_day(cur.get("ts"))):
            return {"status": cur["status"]}
        if not (again or force) and self.spend.over_budget():
            return {"status": "budget", "cap": self.settings().get("research_cap")}  # (the day's cap reached: only by his click)
        A[(symbol, side)] = {"status": "running", "ts": time.time()}

        def go():
            now = time.time()
            used, ok = None, False
            try:
                daily = ticket.chart(symbol, "1d")
                tech = ticket.technical(daily["bars"], side)
                mk = ticket.market(self)
                try:
                    heads = [{"title": n["title"], "source": n["source"], "url": n["url"]} for n in ticket.news(symbol)[:8]]
                except Exception:
                    heads = []
                prompt = ticket.PROMPT.format(day=dt.datetime.now(NY).date().isoformat(), side=side, symbol=symbol,
                                              name=daily.get("name") or symbol, price=daily.get("price"),
                                              tech=json.dumps(tech, ensure_ascii=False), market=json.dumps(mk, ensure_ascii=False),
                                              headlines=json.dumps(heads, ensure_ascii=False))
                tier = self.settings().get("research_tier") or "balanced"
                if asker:  # (one call for everything: the way it was, kept for whoever asks that way)
                    text, used = asker(prompt)
                    done = {"status": "done", "ts": time.time(), "result": ticket.parse_analysis(text)}
                    ok = True
                else:
                    # the three parts side by side, each on the ticket the moment it lands; then the verdict's words
                    ask = part_asker or (lambda kind, text_: ticket.ask_part(kind, text_, tier=tier))
                    fmt = dict(day=dt.datetime.now(NY).date().isoformat(), side=side, symbol=symbol, name=daily.get("name") or symbol,
                               price=daily.get("price"), headlines=json.dumps(heads, ensure_ascii=False))
                    used = {"searches": 0, "input": 0, "output": 0, "cost": 0.0}
                    parts, errors, lock = {}, {}, threading.Lock()

                    def one(kind):
                        try:
                            text_, u = ask(kind, ticket.PARTS[kind].format(**fmt))
                            with lock:
                                for k in used:
                                    used[k] += (u or {}).get(k) or 0
                            got = ticket.parse_part(kind, text_)
                        except Exception as e:
                            with lock:
                                errors[kind] = f"{type(e).__name__}: {e}"[:160]
                            return
                        with lock:
                            parts[kind] = got
                            A[(symbol, side)] = {"status": "running", "ts": now, "result": ticket.merge_parts(parts)}
                    workers = [threading.Thread(target=one, args=(k,), daemon=True, name=f"atlas-ticket-{k}") for k in ticket.PARTS]
                    [w.start() for w in workers]
                    [w.join(150) for w in workers]
                    if not parts:
                        raise ValueError("; ".join(f"{k}: {v}" for k, v in errors.items()) or "לא חזר ניתוח")
                    final = None
                    try:
                        text_, u = ask("final", ticket.FINAL.format(tech=json.dumps(tech, ensure_ascii=False), market=json.dumps(mk, ensure_ascii=False),
                                                                    parts=json.dumps(parts, ensure_ascii=False), **fmt))
                        for k in used:
                            used[k] += (u or {}).get(k) or 0
                        final = ticket.parse_final(text_)
                    except Exception as e:  # (the three parts stand without the summary's words)
                        errors["final"] = f"{type(e).__name__}: {e}"[:160]
                    done = {"status": "done", "ts": time.time(), "result": ticket.merge_parts(parts, final), "errors": errors or None}
                    ok = True
            except Exception as e:
                done = {"status": "error", "ts": time.time(), "error": f"{type(e).__name__}: {e}"[:300]}
                log.warning("Ticket analysis %s: %s", symbol, e)
            try:
                self.spend.record(now, dt.datetime.fromtimestamp(now, NY).date().isoformat(), used, ok)  # (its cost, counted)
            finally:
                A[(symbol, side)] = done
        threading.Thread(target=go, daemon=True, name="atlas-ticket").start()
        return {"status": "running"}

    def ticket_order(self, symbol, side, qty, kind, price=None, trail=None, take_profit=None, confirm=False, now=None, gateway=None):
        """The owner's own trade from the ticket: buy (long) or sell short, qty shares, at the market now (at the open
        outside the session), a limit (buying under the price / shorting over it) or a stop entry (over / under), always
        with a trailing stop of `trail` percent (IBKR's own, trailing from the entry), and a take-profit if given. His
        book's, not Atlas'. {"ids", "at"}."""
        now = now or time.time()
        symbol = ticket.clean_symbol(symbol)
        if side not in ("long", "short"):
            raise ValueError("קנייה או שורט")
        if kind not in ("market", "limit", "stop"):
            raise ValueError("סוג כניסה לא מוכר")
        try:
            qty = int(qty)
            trail = round(float(trail), 2)
            price = float(price) if price not in (None, "") else None
            take_profit = float(take_profit) if take_profit not in (None, "", 0) else None
        except (TypeError, ValueError):
            raise ValueError("ערך לא תקין")
        if qty < 1:
            raise ValueError("לפחות מניה אחת")
        if not 0.1 <= trail <= 30:
            raise ValueError("סטופ נגרר: בין 0.1% ל-30%")
        S = self.settings()
        if not S.get("ibkr_on"):
            raise ValueError("החיבור לאינטראקטיב כבוי בהגדרות")
        if S.get("ibkr_mode") == "live" and not confirm:
            raise ValueError("טרייד בכסף אמיתי צריך את האישור שלך")
        ref = price if kind != "market" else None
        if ref is None:
            try:
                ref = self._price_now(symbol)
            except ValueError:
                ref = ticket.chart(symbol, "1d")["price"]
        if kind != "market" and not price:
            raise ValueError("חסר מחיר הכניסה")
        acc = self.status.get("ibkr_acct") or {}
        cap = min(acc.get("buying_power") or 250_000.0, 250_000.0)
        if qty * ref > cap:
            raise ValueError(f"גדול מדי: ${qty * ref:,.0f} (הכי הרבה ${cap:,.0f})")
        long = side == "long"
        if take_profit and (take_profit <= ref if long else take_profit >= ref):
            raise ValueError("טייק פרופיט חייב להיות " + ("מעל" if long else "מתחת ל") + "מחיר הכניסה")
        with self.ib_lock:
            gw = gateway or self._gateway()
            try:
                ids = gw.place_manual(symbol, "BUY" if long else "SELL", qty, kind, price, trail, take_profit, self._session(now))
            except Exception as e:
                from . import ibkr
                refused = isinstance(e, ibkr.OrderRefused)  # (IBKR's own no, in its words: said as it is)
                self.ibkr_alert("טרייד ידני מהכרטיס", str(e) if refused else f"{type(e).__name__}: {e}", symbol, now)
                raise ValueError(f"לא נשלח: {e}"[:400] if refused else f"אינטראקטיב: {type(e).__name__}: {e}"[:300])
            # (IBKR's answer to it, kept apart from the order ids)
            answer = {k: ids.pop(k) for k in ("status", "confirmed", "note") if k in ids}
            st = self._get("ibkr", {"orders": {}})
            # ("state": followed till it fills (_owner_tickets), and shown meanwhile among his positions; "ref": the
            #  price when it was sent, for an order at the market)
            st["tickets"] = (st.get("tickets") or [])[-199:] + [{"ts": now, "symbol": symbol, "side": side, "qty": qty, "kind": kind,
                                                                  "price": price, "trail": trail, "tp": take_profit, "ids": ids,
                                                                  "mode": S.get("ibkr_mode", "paper"), "state": "waiting",
                                                                  "ref": round(ref, 2), "ib": answer.get("status")}]
            self._set("ibkr", st)
        what = "במחיר שוק" if kind == "market" else f"{'לימיט' if kind == 'limit' else 'בפריצה'} ${price:,.2f}"
        self.note("ibkr", f"📤 {'קנייה' if long else 'שורט'} ידני: {symbol}",
                  f"{qty} מניות {what} · סטופ נגרר {trail:g}%" + (f" · יעד ${take_profit:,.2f}" if take_profit else ""), now=now)
        log.warning("IBKR (the owner's ticket): %s %s %d %s trail %.2f%% tp %s", side, symbol, qty, kind, trail, take_profit)
        self._soon()
        return {"ids": ids, "at": "now" if self._session(now) or kind != "market" else "open",
                # (did IBKR say it took the order: the page says "sent" only then)
                "confirmed": answer.get("confirmed", True), "status": answer.get("status"), "note": answer.get("note")}

    def cancel_order(self, key, now=None, gateway=None):
        """The owner cancels an order of Atlas's still waiting at IBKR (10.11.2026: "orders already waiting in Atlas,
        that I can still cancel"): its entry and its bracket cancelled there, recorded as cancelled by him, and the
        signal removed so it is never sent again by itself. One that already filled: said, nothing done."""
        now = now or time.time()
        with self.ib_lock:
            st = self._get("ibkr", {"orders": {}})
            if key.startswith("oadd:") and key in (st.get("owner_adds") or {}):
                a = st["owner_adds"].pop(key)
                gw = gateway or self._gateway()
                try:
                    gone = not gw.cancel(a["parent"])
                except Exception as e:
                    raise ValueError(f"אינטראקטיב: {type(e).__name__}: {e}"[:300])
                self._set("ibkr", st)
                return {"ok": True, "gone": gone}
            if key.startswith("tkt:"):  # (his own order from the ticket, still waiting: its entry cancelled, its legs with it)
                x = next((x for x in self._tickets_waiting(st) if f"tkt:{(x.get('ids') or {}).get('parent')}" == key), None)
                if x is None:
                    raise ValueError("ההוראה כבר לא ממתינה")
                gw = gateway or self._gateway()
                try:
                    gone = not gw.cancel(x["ids"]["parent"])
                    for leg in ("stop", "target"):
                        if x["ids"].get(leg):
                            gw.cancel(x["ids"][leg])
                except Exception as e:
                    raise ValueError(f"אינטראקטיב: {type(e).__name__}: {e}"[:300])
                x.update(state="gone", why="ביטלת")
                self._set("ibkr", st)
                self.note("ibkr", f"✕ ביטלת הוראה ידנית: {x['symbol']}", f"{x['qty']} מניות", now=now)
                return {"ok": True, "gone": gone}
            o = st["orders"].get(key)
            if not o:
                raise ValueError("אין הוראה כזאת")
            if o["status"] != "sent":
                raise ValueError("ההוראה כבר לא ממתינה" + (" (היא כבר התמלאה)" if o["status"] == "open" else ""))
            gw = gateway or self._gateway()
            ids = o.get("ids") or {}
            try:
                done = gw.cancel(ids["parent"]) if ids.get("parent") else False
                for leg in ("stop", "target"):
                    if ids.get(leg):
                        gw.cancel(ids[leg])
            except Exception as e:
                raise ValueError(f"אינטראקטיב: {type(e).__name__}: {e}"[:300])
            if not done:
                # (IBKR no longer holds it as an open order: it filled, or it is gone. Its own fill decides; none: it's
                # off the books, never "on its way" again)
                try:
                    f = (gw.fills() or {}).get(ids.get("parent")) if hasattr(gw, "fills") else None
                except Exception:
                    f = None
                if f:
                    o.update(status="open", filled=min(f[0], o.get("qty") or f[0]), entry=round(f[1], 2),
                             entry_day=o.get("entry_day") or dt.datetime.fromtimestamp(now, NY).date().isoformat())
                    self._set("ibkr", st)
                    raise ValueError("ההוראה כבר התמלאה: המניות בפוזיציה")
                o.update(status="skipped", why="לא נמצאה באינטראקטיב (נסגרה)", cancelled=now)
                self._set("ibkr", st)
                return {"ok": True, "gone": True}
            o.update(status="skipped", why="בוטלה על ידך", cancelled=now)
            st["dismissed"] = list(st.get("dismissed", [])) + [key]
            self._set("ibkr", st)
        self.note("ibkr", f"✕ בוטלה הוראה: {o['symbol']}", "ההוראה שחיכתה באינטראקטיב בוטלה, ולא תישלח שוב לבד", now=now)
        log.warning("IBKR (the owner's): the order %s cancelled", key)
        return {"ok": True}

    def dismiss_signal(self, key, on=True, now=None):
        """The owner removes a signal from real money's future trades (09.11.2026: "I can decide to remove the signal, or
        enter it anyway"): never sent automatically; on=False puts it back."""
        with self.ib_lock:
            st = self._get("ibkr", {"orders": {}})
            last = str((self.paper_book() or {}).get("last") or "")
            keep = [k for k in st.get("dismissed", []) if k != key and k.rsplit(":", 1)[-1] >= last]
            st["dismissed"] = keep + ([key] if on else [])
            self._set("ibkr", st)
        return {"ok": True}

    def _read_account(self, gw, mode, now):
        """The real account's figures (ibkr.IbGateway.account), kept for the page, with its value over time
        (a reading an hour, for the week's and the month's change)."""
        from . import ibkr
        try:
            acc = gw.account()
        except Exception as e:
            log.warning("IBKR account: %s", e)
            return None
        if acc.get("account") and ibkr.account_problem([acc["account"]], mode):
            return None  # (not the kind of account picked: never shown as it)
        acc = dict(acc, ts=now, mode=mode)
        self.status["ibkr_acct"] = acc
        self.status["ibkr_ts"] = now  # (an answer from the account: the connection is up now)
        if acc.get("net_liq") is not None:
            hist = self._get("ibkr_values", {})
            pts = hist.setdefault(mode, [])
            if not pts or now - pts[-1][0] >= 3600 or pts[-1][2] != acc["account"]:
                pts.append([now, round(acc["net_liq"], 2), acc["account"]])
                del pts[:-5000]
                self._set("ibkr_values", hist)
        return acc

    def mentor_holds(self, sym, mode=None, orders=None):
        """(1.527, the chaos review) Why Atlas' books (its simulation's orders, the owner's buttons on them, the four, the
        live lab) never trade a symbol now: a mentor record in it sent or open in this mode (one account nets them: a
        buy of ours would close his short, a sale his long). None when there's none."""
        mode = mode or self.settings().get("ibkr_mode", "paper")
        orders = orders if orders is not None else self._get("ibkr", {"orders": {}})["orders"]
        if any(o.get("strategy") == "mentor" and o.get("symbol") == sym and o.get("status") in ("sent", "open")
               and o.get("mode", "paper") == mode for o in orders.values()):
            return f"יש עסקה של המנטור ב-{sym} (נשלחה / פתוחה): ספר אחר לא נכנס לידה (אותו חשבון)"
        # (1.570: the radar's trading mode is a book too: nothing of Atlas' beside its open trade in the symbol)
        rt = getattr(getattr(self, "radar", None), "trade", None)
        return rt.holds(sym) if rt is not None else None

    def _live_guard(self, acc, orders, now):
        """Why real money takes no new trade at the next open (None: it can): the owner's open limit. (The daily loss is
        no longer here: the owner, 07.11.2026, "every day is a new day: the losses are always that day's"; these orders go
        while the market is closed, for the next open, so a day's loss never holds the next day's entries. It holds the
        same day's entries during the session: day_loss, for the intraday ones.)"""
        most = self.settings().get("live_max_open") or 0
        # (Atlas' own book: the owner's own positions and losses in the account are never its limit)
        mine = (self.live_book(now) or {}).get("atlas") if most else None
        if most:
            held = len((mine or {}).get("positions") or []) + sum(
                1 for o in orders.values() if o.get("mode") == "live" and o["status"] == "sent" and o.get("strategy") != "mentor")
            if held >= most:
                return f"כבר {held} פוזיציות של אטלס בחשבון (המגבלה {most})"
        return None

    CONNECTED_WITHIN = 180  # seconds: the last good reading of the account, for "connected"

    def live_book(self, now=None, by_hour=True):
        """The real account, for the page while connected with real money: what the strip, the day's summary
        and the dashboard's lists show then (the simulation's figures stay in the simulation tab). None
        when not connected to the real account (or its last reading is over 10 minutes old). by_hour: "today" by the
        part of the day it is (see DAY_EVERY's note); without it, IBKR's own figures by the calendar day, as the daily
        loss limit reads them."""
        now = now or time.time()
        s, acc = self.settings(), self.status.get("ibkr_acct")
        if not (s.get("ibkr_on") and s.get("ibkr_mode") == "live"):
            return None
        # (with real money on, the dashboard is the real account's even when the connection is down: its last
        # reading, marked as not connected, never the simulation's figures in its place)
        connected = bool(acc and acc.get("mode") == "live" and now - acc.get("ts", 0) <= self.CONNECTED_WITHIN
                         and not self.status.get("ibkr_error"))
        state = {"connected": connected, "checked": acc and acc.get("ts"), "error": self.status.get("ibkr_error"),
                 "every": self.IBKR_EVERY}
        if not (acc and acc.get("mode") == "live" and acc.get("net_liq") is not None):
            return dict(state, never=True)
        value = acc["net_liq"]
        pts = [p for p in self._get("ibkr_values", {}).get("live", []) if p[2] == acc["account"]]

        def since(days):  # (the value then: the last reading at or before, else the first there is)
            if not pts:
                return None
            cut = now - days * 86400
            then = next((p[1] for p in reversed(pts) if p[0] <= cut), pts[0][1])
            return value - then
        orders = [o for o in self._get("ibkr", {"orders": {}})["orders"].values() if o.get("mode") == "live"]
        owner_adds = self._get("ibkr", {"orders": {}}).get("owner_adds") or {}
        by_symbol = {o["symbol"]: o for o in sorted(orders, key=lambda o: o["sent"]) if o["status"] == "open"}
        # (the trading day: till 4:00 at night and over the weekend, the one that ended; its trades stay "today's")
        cal = lambda ts: dt.datetime.fromtimestamp(ts, NY).date().isoformat()
        today = trading_day(now) if by_hour else cal(now)
        day_of = lambda ts: (trading_day(ts) if by_hour else cal(ts)) if ts else None
        sess = session_of(now) if by_hour else "open"
        positions, moved = [], 0.0
        avg = lambda xs: sum((x.get("entry") or 0) * (x.get("filled") or 0) for x in xs) / sum(x.get("filled") or 0 for x in xs) \
            if sum(x.get("filled") or 0 for x in xs) else None
        for p in acc.get("positions") or []:
            q = self.quotes.get(p["symbol"])
            prev = (q and q.get("prev_close")) or ((self.__dict__.get("prev_closes") or {}).get(p["symbol"]) or {}).get("prev")
            if q and q.get("source") == "ibkr" and now - q.get("ts", 0) <= 60 and p["shares"]:
                # (IBKR's account figures move every few minutes; its price stream, every second)
                moved += (q["price"] - p["price"]) * p["shares"]
                p = {**p, "price": q["price"], "value": q["price"] * p["shares"],
                     "unrealized": (q["price"] - p["avg_cost"]) * p["shares"]}
            # (a short's shares are below zero, IBKR's way: the mentor's shorts, 1.493. Each book's part is signed the same,
            #  so value, profit and risk (price - cost) x shares come out right for both; only orders of the position's
            #  own side count as its owners'. Until then a short in the account was in none of the three books)
            k = -1 if p["shares"] < 0 else 1
            n_sh = abs(p["shares"])
            mine = [x for x in orders if x["symbol"] == p["symbol"] and x["status"] == "open" and side_of(x) == k]
            # (three hands in one account: Atlas' orders, the mentor's (mentor.py) and the owner's own buys)
            atl = [x for x in mine if x.get("strategy") != "mentor"]
            men = [x for x in mine if x.get("strategy") == "mentor"]
            o = max(atl or men, key=lambda x: x["sent"]) if mine else None
            stop = p.get("stop") or (o and o.get("stop"))
            ours_a, ours_m = sum(x.get("filled") or 0 for x in atl), sum(x.get("filled") or 0 for x in men)
            ours = ours_a + ours_m
            sys_sh = k * min(ours_a, n_sh)
            men_sh = k * min(ours_m, max(0.0, n_sh - abs(sys_sh)))
            tight = max if k > 0 else min  # (the stop nearest the price: the highest under a long, the lowest over a short)
            loose = min if k > 0 else max
            X = (self.__dict__.get("ext_quotes") or {}).get(p["symbol"])
            own = self.day_price(p["symbol"], now) if by_hour else None  # (outside the session: today by the prices themselves)
            # (the percent "from the close": the last close before this trading, yesterday's in the pre-market, today's after it)
            ref = (own["base"] if sess == "pre" else own["close"]) if own else prev
            ext = ({"session": X["session"], "price": X["price"], "pct": X["price"] / ref - 1 if ref else None,
                    "usd": (X["price"] - p["price"]) * p["shares"], "ts": X["ts"]}
                   if X and sess in ("pre", "post") and X.get("session") == sess and now - X["read"] <= 600 else None)
            positions.append({**p, "ext": ext, "strategy": o and o["strategy"], "day": o and o.get("entry_day"), "stop": stop,
                              "prev_close": prev, "sys_shares": sys_sh, "sys_cost": avg(atl), "man_shares": p["shares"] - sys_sh - men_sh,
                              "atlas_strategy": atl and max(atl, key=lambda x: x["sent"])["strategy"],
                              "atlas_day": atl and max(atl, key=lambda x: x["sent"]).get("entry_day"),
                              "atlas_stop": tight((x["stop"] for x in atl), default=None),
                              # (where the stop started, at the entry, and the target: the positions' bar, 30.10.2026)
                              "atlas_stop0": loose((x.get("stop0") or x["stop"] for x in atl), default=None),
                              "atlas_target": next((x.get("target") for x in sorted(atl, key=lambda x: -x["sent"]) if x.get("target")), None),
                              "men_stop0": loose((x.get("stop0") or x["stop"] for x in men), default=None),
                              "men_shares": men_sh, "men_cost": avg(men), "men_stop": tight((x["stop"] for x in men), default=None),
                              "side": "short" if k < 0 else "long",
                              "men_day": men and max(men, key=lambda x: x["sent"]).get("entry_day"),
                              "men_target": next((x.get("target") for x in men if x.get("target")), None),
                              "men_units": round(sum(x.get("units") or 0 for x in men), 3),
                              # (the stock's own move today, from yesterday's close; and who bought the shares)
                              "day_pct": (own["price"] / own["base"] - 1 if own
                                          else p["daily"] / (p["value"] - p["daily"]) if p.get("daily") is not None and p["value"] - p["daily"]
                                          else p["price"] / prev - 1 if prev else None),
                              "day_usd": ((own["price"] - own["base"]) * p["shares"] if own
                                          else p["daily"] if p.get("daily") is not None else (p["price"] - prev) * p["shares"] if prev else None),
                              # (outside the session: the price now, the close the day is counted from, and whether the
                              #  price is of the trading outside the session)
                              "day_price": own and own["price"], "day_base": own and own["base"], "day_ext": bool(own and own["ext"]),
                              "day_base_day": own and own["base_day"],
                              "source": ("mentor" if not ours_a else "system" if not ours_m else "mixed")
                              if ours >= n_sh - 1e-6 and ours else "mixed" if ours else "manual",
                              "risk": (max(0.0, (p["avg_cost"] - stop) * p["shares"]) if stop else abs(p["value"])),
                              # (what the system bought, against what IBKR says the account holds)
                              "ours": ours,
                              "closing": any(x.get("exit_sent") for x in mine),
                              "adding": sum(1 for x in orders if x["symbol"] == p["symbol"] and x["status"] == "sent")
                              + sum(1 for a in owner_adds.values() if a["symbol"] == p["symbol"]),
                              # (the orders still on their way: since when, and IBKR's own word on each; 11.11.2026)
                              "adding_orders": [{"key": x["key"], "sent": x["sent"], "qty": x.get("qty"), "ib": x.get("ib_status"),
                                                 "why": x.get("ib_why")} for x in orders if x["symbol"] == p["symbol"] and x["status"] == "sent"]
                              + [{"key": a["key"], "sent": a["sent"], "qty": a["qty"], "ib": a.get("ib"), "why": None}
                                 for a in owner_adds.values() if a["symbol"] == p["symbol"] and a.get("mode", "live") == "live"]})
        closed = [o for o in orders if o["status"] == "closed" and day_of(o.get("closed")) == today and o.get("strategy") != "mentor"]
        entered = [o for o in orders if o["status"] in ("open", "closed") and o.get("entry_day") == today and o.get("strategy") != "mentor"]
        first = pts[0][0] if pts else now
        value += moved
        books = self._split_books(positions, orders, now, today, day_of)
        # (the owner's own orders still waiting to fill: shown among his positions, greyed, with all their figures)
        waiting = []
        for x in self._tickets_waiting(self._get("ibkr", {"orders": {}}), "live"):
            q = self.quotes.get(x["symbol"]) or (self.__dict__.get("ext_quotes") or {}).get(x["symbol"])
            entry = x.get("price") or x.get("ref")
            long = x["side"] == "long"
            waiting.append({"key": f"tkt:{(x.get('ids') or {}).get('parent')}", "symbol": x["symbol"], "side": x["side"], "qty": x["qty"],
                            "kind": x["kind"], "entry": entry, "trail": x.get("trail"), "target": x.get("tp"), "sent": x["ts"],
                            "stop": round(entry * (1 - x["trail"] / 100 if long else 1 + x["trail"] / 100), 2) if entry and x.get("trail") else None,
                            "price": q and q.get("price"), "ib": x.get("ib"), "filled": x.get("filled") or 0})
        books["manual"]["pending"] = waiting
        try:  # (the mentor's entries not in yet, in his table greyed, as Atlas': 1.493)
            books["mentor"]["pending"] = self.mentor.pending(orders, now)
        except Exception as e:
            log.warning("The mentor's waiting entries: %s", e)
            books["mentor"]["pending"] = []
        # (Atlas' own entries not in yet, in the robot's table greyed: the owner, 27.11.2026, "I don't want a list of entry
        #  stocks waiting: from now on every entry order appears in our bot's table of trades, half transparent, so I can
        #  understand what got in and what didn't")
        try:
            books["atlas"]["pending"] = self._atlas_waiting(orders, now)
        except Exception as e:
            log.warning("Atlas' waiting entries: %s", e)
            books["atlas"]["pending"] = []
        # (the account's own day: IBKR's during the session; outside it, the same rule as each position's, with what
        #  Atlas' and the mentor's trades closed today; known only when every position has its prices)
        priced = [p for p in positions if p.get("day_price") is not None]
        if sess != "open" and positions and len(priced) == len(positions):
            # (the three books' own days: each counts shares bought today from their entry, and what it closed today)
            day_total = books["atlas"]["today"] + books["mentor"]["today"] + books["manual"]["today"]
            value_now = value + sum((p["day_price"] - p["price"]) * p["shares"] for p in positions)
            how = "prices"
        else:
            day_total, value_now, how = acc.get("daily"), value, "ibkr"
        bases = sorted({p["day_base_day"] for p in priced if p.get("day_base_day")})
        day_info = {"session": sess, "date": today, "how": how, "base_day": bases[-1] if bases else None,
                    "ext": any(p.get("day_ext") for p in positions), "priced": len(priced), "of": len(positions)}
        return {**state, **books, "account": acc["account"], "ts": acc["ts"], "value": value, "cash": acc.get("cash"),
                "buying_power": acc.get("buying_power"), "today": day_total, "today_ibkr": acc.get("daily"), "value_now": value_now,
                "day": day_info,
                "today_base": value - (acc.get("daily") or 0.0),
                "week": since(7), "month": since(30), "total": value - pts[0][1] if pts else 0.0,
                "since": day_of(first), "open_risk": sum(p["risk"] for p in positions), "positions": positions,
                "entered": len(entered), "entered_open": sum(1 for o in entered if o["status"] == "open"),
                "closed": [{k: o.get(k) for k in ("symbol", "strategy", "entry", "exit", "filled", "pnl", "why")} for o in closed],
                "realized": books["atlas"]["realized_today"],
                "floating_today": sum(p["unrealized"] for p in books["atlas"]["positions"] if p["day"] == today),
                "waiting": sum(1 for o in orders if o["status"] == "sent" and o.get("strategy") != "mentor"),
                "limits": {"daily_loss": s.get("live_daily_loss") or 0, "max_open": s.get("live_max_open") or 0},
                "session": session_of(now)}

    def _split_books(self, positions, orders, now, today, day_of):
        """The account in three (the owner, 28.10.2026: he buys in it too, and the mentor's signals are traded in it):
        Atlas' own book (the shares its orders bought, at its own entries, its own closed trades), the mentor's
        (the same, of mentor.py's orders) and the owner's (the rest). Atlas' limits, its money and its risk are
        its book's only; the owner's positions and the mentor's aren't its business."""
        SH = {"atlas": "sys_shares", "mentor": "men_shares", "manual": "man_shares"}

        def part(kind):
            rows = []
            for p in positions:
                sh = p[SH[kind]]  # (signed: below zero for a short, 1.493)
                if abs(sh) <= 1e-9:
                    continue
                cost = {"atlas": p["sys_cost"], "mentor": p["men_cost"]}.get(kind) or p["avg_cost"]
                stop = {"atlas": p.get("atlas_stop"), "mentor": p.get("men_stop")}.get(kind) or p.get("stop")
                day = {"atlas": p.get("atlas_day"), "mentor": p.get("men_day")}.get(kind)
                own = p.get("day_price") is not None  # (outside the session: the price of the hour and yesterday's close)
                px = p["day_price"] if own else p["price"]
                prev = p["day_base"] if own else p.get("prev_close")
                base = cost if kind != "manual" and day == today else prev  # (bought today: its day starts at the entry)
                day_usd = (px - base) * sh if base else None
                day_pct = (px / base - 1) * (1 if sh > 0 else -1) if base else None
                if kind == "manual" and not own and p.get("daily") is not None and p["shares"]:
                    # (the owner's own: IBKR's own figure for today, which knows when he bought; 09.11.2026)
                    day_usd = p["daily"] * sh / p["shares"]
                    day_pct = day_usd / abs(p["price"] * sh - day_usd) if p["price"] * sh - day_usd else None
                ext = p.get("ext") and dict(p["ext"], usd=(p["ext"]["price"] - p["price"]) * sh)  # (this book's shares)
                rows.append({**p, "shares": sh, "avg_cost": cost, "value": p["price"] * sh, "unrealized": (p["price"] - cost) * sh,
                             "ext": ext, "value_now": px * sh, "unrealized_now": (px - cost) * sh,
                             "day_usd": day_usd, "day_pct": day_pct, "stop": stop, "day": day,
                             "source": {"atlas": "system", "mentor": "mentor"}.get(kind, "manual"),
                             "risk": max(0.0, (cost - stop) * sh) if stop else abs(p["price"] * sh),  # (a short without a stop: all of it)
                             "strategy": {"atlas": p.get("atlas_strategy"), "mentor": "mentor"}.get(kind),
                             "target": {"atlas": p.get("atlas_target"), "mentor": p.get("men_target")}.get(kind),
                             "stop0": {"atlas": p.get("atlas_stop0"), "mentor": p.get("men_stop0")}.get(kind),
                             "units": p.get("men_units") if kind == "mentor" else None})
            return rows

        def book(kind):
            rows = part(kind)
            own = [o for o in orders if (o.get("strategy") == "mentor") == (kind == "mentor")]
            closed = [o for o in own if o["status"] == "closed" and o.get("closed")]
            realized = lambda days: sum(o.get("pnl") or 0 for o in closed if now - o["closed"] <= days * 86400)
            open_pnl = sum(p["unrealized"] for p in rows)
            shut = [o for o in closed if day_of(o["closed"]) == today]
            # (today's part of a trade closed today: from yesterday's close, or from its entry when it came in today;
            #  until 27.11.2026 its whole profit since the entry counted as today's, as IBKR's day doesn't)
            today_closed = sum(self._closed_today(o, today) for o in shut)
            moves = [p["day_usd"] for p in rows if p["day_usd"] is not None]
            entered = [o for o in own if o["status"] in ("open", "closed") and o.get("entry_day") == today]
            wins = [o for o in closed if (o.get("pnl") or 0) > 0]
            return {"positions": rows, "value": sum(p["value"] for p in rows), "open_pnl": open_pnl,
                    "value_now": sum(p["value_now"] for p in rows), "open_now": sum(p["unrealized_now"] for p in rows),
                    "today": today_closed + sum(moves), "realized_today": today_closed,
                    "week": realized(7) + open_pnl, "month": realized(30) + open_pnl,
                    "total": sum(o.get("pnl") or 0 for o in closed) + open_pnl,
                    "open_risk": sum(p["risk"] for p in rows), "trades": len(closed),
                    "win_rate": len(wins) / len(closed) if closed else None,
                    "closed": [{k: o.get(k) for k in ("symbol", "strategy", "entry", "exit", "filled", "pnl", "why")} for o in shut],
                    "entered": len(entered), "entered_open": sum(1 for o in entered if o["status"] == "open"),
                    "waiting": sum(1 for o in own if o["status"] == "sent")}
        theirs = part("manual")
        manual = {"positions": theirs, "value": sum(p["value"] for p in theirs),
                  "open_pnl": sum(p["unrealized"] for p in theirs),
                  "value_now": sum(p["value_now"] for p in theirs), "open_now": sum(p["unrealized_now"] for p in theirs),
                  "today": sum(p["day_usd"] or 0 for p in theirs), "today_known": all(p["day_usd"] is not None for p in theirs),
                  "open_risk": sum(p["risk"] for p in theirs)}
        return {"atlas": book("atlas"), "mentor": book("mentor"), "manual": manual}

    def ibkr_view(self):
        """The orders and trades in the IBKR account, each beside the simulation's same trade."""
        st = self._get("ibkr", {"orders": {}})
        book = self.paper_book() or {"open": [], "trades": []}
        sims = {x.get("id"): x for x in book["open"]}
        sims.update({x["id"]: x for x in book["trades"][-500:]})
        rows = []
        for o in sorted(st["orders"].values(), key=lambda o: -o["sent"]):
            sim = sims.get(f"{o['strategy']}:{o['symbol']}:{o.get('entry_day')}") if o.get("entry_day") else None
            rows.append({**{k: o.get(k) for k in ("key", "strategy", "symbol", "qty", "filled", "stop", "ceiling", "target",
                                                   "status", "entry", "exit", "why", "pnl", "signal_day", "entry_day")},
                         "mode": o.get("mode", "paper"),
                         "sim": sim and {"entry": round(sim["entry"], 2), "exit": sim.get("exit"), "pnl": sim.get("pnl"),
                                         "shares": sim.get("shares"), "why": sim.get("why")}})
        return {"on": self.settings().get("ibkr_on"), "mode": self.settings().get("ibkr_mode", "paper"),
                "auto": self.settings().get("ibkr_auto", True), "proposals": self.proposals(),
                "rr_override": self.settings().get("rr_override"),
                "alerts": [a for a in self._get("ibkr_alerts", []) if a["ts"] > max(time.time() - 86400, self._get("ibkr_alerts_cleared", 0))][-8:][::-1],
                "live_size": self.settings().get("live_size"), "account": self.status.get("ibkr_account"),
                "error": self.status.get("ibkr_error"), "checked": self.status.get("ibkr_ts"),
                "down_since": self.status.get("ibkr_down_since"), "reconnect": self.status.get("reconnect"),
                "reconnect_every": self.RECONNECT_EVERY if int(self.status.get("reconnect_tries") or 0) < self.RECONNECT_FAST
                else self.RECONNECT_SLOW,
                "host": self.ibkr.host if self.ibkr else None, "rows": rows[:200]}

    # ---------- the loops ----------
    def tick(self, now=None):
        """Every minute: the simulation after new data, the open trades' prices while the market is open,
        the news, and the day's review once it's due."""
        now = now or time.time()
        try:
            self.paper_step()
        except Exception as e:
            log.warning("Atlas simulation: %s", e)
        if self.market_open(now) and now - self.status.get("quotes_ts", 0) >= 60:
            self.status["quotes_ts"] = now
            try:
                self.intraday_entries(now)
            except Exception as e:
                log.warning("Atlas entries during the day: %s", e)
            self.refresh_quotes()
            try:
                self.intraday_stops(now)
            except Exception as e:
                log.warning("Atlas stops during the day: %s", e)
        if now - self.status.get("ext_ts", 0) >= (60 if session_of(now) in ("pre", "post") else self.EXT_CLOSED_EVERY) \
                and session_of(now) != "open":
            # (closed too, seldom: the day's last price after the close, there again after a restart)
            self.status["ext_ts"] = now
            self.refresh_extended(now)
        if now - self.status.get("day_ts", 0) >= 60:
            self.status["day_ts"] = now
            self.refresh_day_closes(now)
        if (os.environ.get("FLY_APP_NAME") or os.environ.get("IBKR_HOST")) and now - self.status.get("prev_ts", 0) >= 60:
            self.status["prev_ts"] = now
            self.refresh_prev_closes(now)
        if now - self.status.get("news_ts", 0) >= 600:
            self.status["news_ts"] = now
            try:
                self.refresh_news()
                self.news_summary(now)
            except Exception as e:
                self.status["news_error"] = f"{type(e).__name__}: {e}"[:160]
        try:
            self.preclose_tick(now)  # (1.511: the pre-close shadow card; nothing is sent)
        except Exception as e:
            log.warning("Atlas pre-close shadow card: %s", e)
        try:
            self.lab_tick(now)
        except Exception as e:
            self.status["lab_error"] = f"{type(e).__name__}: {e}"[:300]
        try:
            self.backfill.tick(now)  # (years of IBKR's minute bars, while the market is closed: in its own thread)
        except Exception as e:
            log.warning("Atlas backfill: %s", e)
        self.streaks_tick()
        try:
            self.sizing_tick(now)
        except Exception as e:
            log.warning("Atlas sizing: %s", e)
        if now - ((self._get("audit") or {}).get("ts") or 0) >= 20 * 3600:  # (the calculations' audit, once a day)
            try:
                self.run_audit(now)
            except Exception as e:
                log.warning("Atlas audit: %s", e)
        try:
            self.mentor.tick(now)  # (the stale ones let go, even with the gateway down)
        except Exception as e:
            log.warning("Mentor: %s", e)
        try:
            self.warm_backtest()
        except Exception as e:
            log.warning("Atlas backtest ahead: %s", e)
        try:
            self._auto_reconnect(now)
        except Exception as e:
            log.warning("Atlas reconnect: %s", e)
        try:
            self.portbot.tick(now)
        except Exception as e:
            log.warning("Portfolio bot: %s", e)
        if now - self.status.get("ibkr_tried", 0) >= self.IBKR_EVERY:
            self.status["ibkr_tried"] = now
            try:
                self.ibkr_tick(now)
            except Exception as e:
                self.status["ibkr_error"] = f"{type(e).__name__}: {e}"[:300]
        try:
            with self.eq.lock:
                prepared = self.eq.prepared
            self.daily_review(equity.picture(prepared), now)
        except Exception as e:
            self.status["review_error"] = f"{type(e).__name__}: {e}"[:160]

    def run(self, stop):
        while not stop.is_set():
            try:
                self.tick()
            except Exception:  # (07.11.2026, the audit: one fault in a pass ended Atlas' loop until the next restart)
                log.exception("Atlas pass")
            hit = self.__dict__.get("_view_slow_cache")
            if not hit or time.time() - hit[2] > self.VIEW_WARM:
                self._refresh_slow()  # (the page's slow part kept warm: an opening after hours away never waits for it)
            stop.wait(60)

    LIVE_EVERY = 1  # seconds: the real account and the prices, while IBKR answers (the owner, 28.10.2026: every second)

    def live_tick(self, now=None):
        """Every few seconds while the gateway is connected: the real account read again, and during the
        session the prices of every position and every open trade of the simulation in real time (IBKR's
        stream: nothing is fetched), the simulation's stops moved on them. Nothing without the gateway:
        Yahoo's prices stay on the minute's pass."""
        now = now or time.time()
        gw = self.ibkr
        if gw is None or not gw.connected():
            return False
        S = self.settings()
        acc = self._read_account(gw, S.get("ibkr_mode", "paper"), now) if S.get("ibkr_on") else None
        if not self.market_open(now):
            return True
        book = self.paper_book() or {}
        symbols = {t["symbol"] for t in book.get("open", [])} | {p["symbol"] for p in (acc or {}).get("positions") or []} \
            | self.mentor.watch()
        got = 0
        for sym in sorted(symbols):
            try:
                q = gw.quote(sym, now)
            except Exception as e:
                self.status["ibkr_data_error"] = f"{sym}: {type(e).__name__}: {e}"[:160]
                continue
            if q:
                self.quotes[sym] = q
                got += 1
        if got:
            self.status.update(quotes_source="ibkr", quotes_source_ts=now)
            try:
                self.intraday_stops(now)
            except Exception as e:
                log.warning("Atlas stops (real time): %s", e)
            try:
                self.mentor.tick(now)  # (the mentor's "above 240" / "below 3.8", on the second's prices)
            except Exception as e:
                log.warning("Mentor triggers: %s", e)
            try:
                self.mentor.guard(now)  # (1.512: his stop, on the second's prices)
            except Exception as e:
                log.warning("Mentor stops: %s", e)
        return True

    def live_loop(self, stop):
        while not stop.is_set():
            try:
                self.live_tick()
            except Exception as e:
                log.warning("Atlas live loop: %s", e)
            stop.wait(self.LIVE_EVERY)

    def livelab_loop(self, stop):
        while not stop.is_set():
            try:
                self.livelab.tick()
            except Exception as e:
                log.warning("Atlas live lab: %s", e)
            stop.wait(1)

    def start(self, stop):
        threading.Thread(target=self.run, args=(stop,), daemon=True, name="atlas").start()
        threading.Thread(target=self.livelab_loop, args=(stop,), daemon=True, name="atlas-livelab").start()
        threading.Thread(target=self.live_loop, args=(stop,), daemon=True, name="atlas-live").start()
        # (the mentor's prices from Yahoo, its queue and its watchdog, on a thread of their own: 1.496)
        threading.Thread(target=self.mentor.loop, args=(stop,), daemon=True, name="atlas-mentor").start()
        threading.Thread(target=self.videos.loop, args=(stop,), daemon=True, name="atlas-mentor-videos").start()
        threading.Thread(target=self.learn_loop, args=(stop,), daemon=True, name="atlas-brain").start()
        threading.Thread(target=self.big4.loop, args=(stop,), daemon=True, name="atlas-big4").start()
        threading.Thread(target=self.big4.brain_loop, args=(stop,), daemon=True, name="atlas-big4-brain").start()
        threading.Thread(target=self.radar.loop, args=(stop,), daemon=True, name="atlas-radar").start()
        threading.Thread(target=self.discovery.loop, args=(stop,), daemon=True, name="atlas-discovery").start()

    # ---------- the strategies' lanes: lab -> simulation -> real money (the owner, 29.10.2026) ----------
    @staticmethod
    def _summ(rows):
        """rows: (pnl, paid) -> {n, wins, pnl, paid, roi, pess} (pess: lab.money_weighted's, from 10 trades)."""
        from .lab import money_weighted
        n, paid = len(rows), sum(p for _, p in rows)
        roi, pess = money_weighted(rows, 1.645) if n and paid > 0 else (None, None)
        return {"n": n, "wins": sum(1 for x, _ in rows if x > 0), "pnl": round(sum(x for x, _ in rows), 2), "paid": round(paid, 2),
                "roi": roi, "pess": pess if n >= 10 else None}

    def lane_view(self):
        """Each strategy where it is (the lab, the simulation, real money) with its own figures in each, from its
        first trade there, and the lab's on the same days beside them (the backtest of the same rules)."""
        book = self.paper_book() or {"open": [], "trades": []}
        orders = [o for o in self._get("ibkr", {"orders": {}})["orders"].values() if o.get("mode") == "live"]
        tests, L = self.strategy_tests(), self.lanes()
        plans = self.plans(list(equity.STRATEGIES))
        day = lambda ts: dt.datetime.fromtimestamp(ts, NY).date().isoformat()
        out = []
        for k, v in equity.STRATEGIES.items():
            closed = [t for t in book.get("trades", []) if t["strategy"] == k and t.get("why") != "open"]
            opened = [t for t in book.get("open", []) if t["strategy"] == k]
            days = [t["in"] for t in closed] + [t["day"] for t in opened]
            sim_since = min(days) if days else book.get("started")
            mine = [o for o in orders if o["strategy"] == k and o["status"] in ("open", "closed")]
            live_since = day(min(o["sent"] for o in mine)) if mine else None
            lite = (tests.get(k) or {}).get("lite") or []
            lab = lambda since: self._summ([(p, c) for d, p, c in lite if since and d >= since])
            P = plans.get(k) or {}
            out.append({"key": k, **{x: v[x] for x in ("name", "by", "rule")}, "sim_state": L["sim"][k], "live_state": L["live"][k],
                        "params": {x: P.get(x) for x in ("entry", "stop_atr", "max_stop_pct", "rr", "breakeven_r", "trail_r", "trail_atr", "max_hold")},
                        "sim": {**self._summ([(t["pnl"], t["entry"] * t["shares"]) for t in closed]), "open": len(opened), "since": sim_since},
                        "live": {**self._summ([(o.get("pnl") or 0, (o.get("entry") or 0) * (o.get("filled") or 0)) for o in mine if o["status"] == "closed"]),
                                 "open": sum(1 for o in mine if o["status"] == "open"), "since": live_since},
                        "lab": {"history": self._summ([(p, c) for _, p, c in lite]), "same_sim": lab(sim_since), "same_live": lab(live_since),
                                "test": (tests.get(k) or {}).get("new")}})
        # The intraday variants (experiment 1, livelab.LIVE): their simulation is the scanner's own record from the day
        # the owner moved them there; their real money, the real orders of livelab.Real; the lab, the recorded
        # history (and the days since in real time), in R ($30 risked a trade).
        hist = {r["variant"]: r for r in ((self._get("lab") or {}).get("board") or [])}
        fwd = {r["variant"]: r for r in ((self._get("livelab_board") or {}).get("rows") or [])}
        since = self.settings().get("lanes_since") or {}
        real = [o for o in self._get("livelab_real", {"orders": {}})["orders"].values()]
        today_rows = (self._get("livelab") or {}).get("rows") or {}
        for k in livelab.LIVE:
            h, f = hist.get(k) or {}, fwd.get(k) or {}
            sim_since = (since.get("sim") or {}).get(k)
            simr = self.livelab.day_rows(k, sim_since) if L["sim"][k] != "out" else []
            mine = [o for o in real if o.get("variant") == k and o["status"] in ("open", "closed")]
            r_of = lambda rows: (sum(r for r in rows) / len(rows)) if rows else None
            out.append({"key": k, "kind": "intraday", "name": scalp.NAMES[k], "by": "ניסוי 1: פריצת הפתיחה (תוך-יומי)", "rule": scalp.NAMES[k],
                        "sim_state": L["sim"][k], "live_state": L["live"][k], "params": {},
                        "sim": {**self._summ([(t["pnl"], t["entry"] * t["shares"]) for t in simr]), "r": r_of([t["r"] for t in simr]),
                                "open": sum(1 for t in today_rows.get(k, []) if t.get("open")) if L["sim"][k] != "out" else 0, "since": sim_since},
                        "live": {**self._summ([(o.get("pnl") or 0, (o.get("entry") or 0) * o.get("qty", 0)) for o in mine if o["status"] == "closed"]),
                                 "r": r_of([o.get("r_actual") or 0 for o in mine if o["status"] == "closed"]),
                                 "open": sum(1 for o in mine if o["status"] == "open"), "since": (since.get("live") or {}).get(k)},
                        "lab": {"history": {"n": h.get("trades") or 0, "wins": round((h.get("win_rate") or 0) * (h.get("trades") or 0)),
                                            "pnl": h.get("pnl") or 0, "roi": None, "pess": None, "r": h.get("r_per_trade"),
                                            "z": h.get("day_z"), "vs": h.get("vs_placebo"), "status": h.get("status"), "next": h.get("next")},
                                "fwd": {"n": f.get("trades") or 0, "pnl": f.get("pnl") or 0, "r": f.get("r_per_trade"), "vs": f.get("vs_placebo"),
                                        "status": f.get("status")}}})
        return out

    # ---------- the pages ----------
    # ---------- the deep review (the owner, 15.11.2026: "the most advanced model, over all the strategies, once") ----------
    def deep_review_start(self, asker=None):
        """Claude's most capable model over every strategy and its results, in a thread; its suggestions run over the five
        years at once (training, validation, the locked test) beside the rules now. The owner's click: past the day's cap."""
        if not os.environ.get("ANTHROPIC_API_KEY") and asker is None:
            raise ValueError("חסר ANTHROPIC_API_KEY בשרת")
        with self.eq.lock:
            ready = bool(self.eq.prepared.get("SPY"))
        if not ready:
            raise ValueError("הנתונים של המניות עוד נטענים")
        if self.__dict__.get("_deep_running"):
            return {"status": "running"}
        self._deep_running = True
        self._set("deep_review", {"status": "running", "ts": time.time(), "stage": "אוסף את הנתונים"})

        def go():
            now = time.time()
            used, ok, out = None, False, None
            try:
                data = deepreview.atlas_data(self)
                self._set("deep_review", {"status": "running", "ts": now, "stage": "המודל קורא וחושב (כמה דקות)"})
                text, used = (asker or deepreview.ask)(deepreview.ATLAS_PROMPT.format(data=json.dumps(data, ensure_ascii=False, default=str)))
                raw = deepreview.parse(text)
                items = deepreview.atlas_clean(self, raw)
                self._set("deep_review", {"status": "running", "ts": now, "stage": f"מריץ {len(items)} הצעות על חמש השנים"})
                base_runs = {}
                for it in items:
                    if it["base"] not in base_runs:
                        base_runs[it["base"]] = deepreview.atlas_test(self, it["base"], {})
                    it["now"] = base_runs[it["base"]]
                    it["test"] = deepreview.atlas_test(self, it["base"], it["change"])
                out = {"status": "done", "ts": time.time(), "report": str(raw.get("report") or "")[:3000],
                       "strategies": [{k: str(x.get(k) or "")[:300] for k in ("key", "verdict", "weak", "why")}
                                      for x in (raw.get("strategies") or []) if isinstance(x, dict)][:20],
                       "items": items, "cost": round((used or {}).get("cost") or 0.0, 2)}
                ok = True
                self.note("brain", "🔬 הבדיקה העמוקה של האסטרטגיות מוכנה", f"{len(items)} הצעות נבדקו על ההיסטוריה", "good")
            except Exception as e:
                out = {"status": "error", "ts": time.time(), "error": f"{type(e).__name__}: {e}"[:300],
                       "cost": round((used or {}).get("cost") or 0.0, 2)}
                log.warning("Atlas deep review: %s", e)
            try:
                self.spend.record(now, dt.datetime.fromtimestamp(now, NY).date().isoformat(), used, ok)  # (its cost, counted)
            finally:
                self._set("deep_review", out)
                self._deep_running = False
        threading.Thread(target=go, daemon=True, name="atlas-deep").start()
        return {"status": "running"}

    def deep_review_view(self):
        R = self._get("deep_review") or {"status": "none"}
        if R.get("status") == "running" and not self.__dict__.get("_deep_running"):  # (the server was updated under it)
            R = {"status": "error", "ts": R.get("ts"), "error": "הבדיקה נקטעה כי השרת התעדכן באמצע. אפשר להתחיל שוב."}
        return R

    def deep_review_apply(self, i):
        """The owner applies one suggestion: its rules become the brain's for that strategy (from here the brain goes on
        from them; the old ones kept in its history)."""
        R = self._get("deep_review") or {}
        items = R.get("items") or []
        if not 0 <= int(i) < len(items):
            raise ValueError("אין הצעה כזאת")
        it = items[int(i)]
        if it.get("applied"):
            return {"ok": True, "applied": True}
        T = it.get("test") or deepreview.atlas_test(self, it["base"], it["change"])
        b = self.brain()
        mine = b.get(it["base"]) or {"tried": 0, "kept": 0, "history": []}
        rec = {"ts": time.time(), "strategy": it["base"], "change": it["change"], "old": T["training"]["expectancy_usd"],
               "val": T["validation"]["expectancy_usd"], "kept": True, "why": "deep"}
        with self.eq.lock:
            prepared = self.eq.prepared
        port = self.port()
        r = equity.backtest(prepared, it["base"], {**T["params"], **{x: port[x] for x in ("account", "risk_pct", "max_position", "max_open", "regime")}})
        mine.update(params=T["params"], old=r["split"]["old"], val=r["split"]["val_stats"], since=time.time())
        mine["history"] = (mine.get("history") or [])[-29:] + [rec]
        b[it["base"]] = mine
        self._set("brain", b)
        self._set("brain_v", BRAIN_VERSION)
        it["applied"] = time.time()
        self._set("deep_review", R)
        self.__dict__["_view_gen"] = self.__dict__.get("_view_gen", 0) + 1
        self.note("brain", f"🔬 הוחלה הצעה של הבדיקה העמוקה: {equity.STRATEGIES[it['base']]['name']}",
                  ", ".join(f"{NAMES.get(k, k)} {v}" for k, v in it["change"].items()), "good")
        return {"ok": True, "applied": True}

    def strategy_tests(self):
        """Each strategy at the system's rules (the brain's), by part of the history: training, validation
        and the locked test (kept until the data or the rules change)."""
        with self.eq.lock:
            prepared, version = self.eq.prepared, self.eq.version
        if not prepared.get("SPY"):
            return {}
        plans, port = self.plans(list(equity.STRATEGIES)), self.port()
        key = (version, json.dumps(plans, sort_keys=True, default=str))
        if self._tests[0] != key:
            out = {}
            mine = self.settings().get("rr_override") is not None
            system = self.plans(list(equity.STRATEGIES), system=True) if mine else {}
            for k, P in plans.items():
                r = equity.portfolio(prepared, {k: P}, port)
                out[k] = {x: r["split"][x] for x in ("old", "val_stats", "new", "robust", "val", "cut")}
                # (every trade, light: the strategy cards set the lab beside the simulation and real money)
                out[k]["lite"] = [(t["in"], round(t["pnl"], 2), round(t["entry"] * t["shares"], 2)) for t in r["trades"]]
                if mine:  # (the owner's target against the system's own, on the same history: what his choice is worth)
                    out[k]["system"] = {x: equity.portfolio(prepared, {k: system[k]}, port)["split"][x] for x in ("old", "new")}
            self._tests = (key, out)
        return self._tests[1]

    VIEW_SLOW = 30  # seconds the page's slow part is kept (the market's picture, the lab, the news...): 04.11.2026

    def view(self, fast=False):
        """The page. Its fast part (the account, the positions, the prices, the mentor, the orders) is worked out for every
        ask; the slow part (the market's picture and charts, the strategies and the brain, the lab, the sizing, the news,
        why no trade) is kept VIEW_SLOW seconds, or until something it shows is changed (the owner, 04.11.2026: "Atlas
        takes ages to load"; it was all worked out every second, on the bot's one processor). fast: that part alone."""
        t0 = time.time()
        out = self._view_fast()
        if not fast:
            out = {**self._slow_part(), **out}
        out["took_ms"] = round((time.time() - t0) * 1000)
        return out

    VIEW_WARM = 240  # seconds: the slow part is worked out again behind the scenes at least this often (run)

    def _slow_part(self):
        """The page's slow part, never waited for once it was worked out a first time (the owner, 18.11.2026: "it takes
        ages to load"; opening the page after half a minute away worked it all out again, seconds on the bot's one
        processor, the loading screen up meanwhile). Fresh: as is. Only old, or the system wrote something it shows: the
        one kept goes out at once, and a fresh one is worked out behind it for the next look, seconds away. Something the
        owner himself changed (his settings, a strategy's lane, any button of his: web.py): worked out now, so his click
        shows at once."""
        gen, soft = self.__dict__.get("_view_gen", 0), (self.__dict__.get("_view_soft", 0), self.eq.version)
        hit = self.__dict__.get("_view_slow_cache")
        if hit and hit[0] == gen:
            if hit[1] != soft or time.time() - hit[2] >= self.VIEW_SLOW:
                self._refresh_slow()
            return hit[3]
        slow = self._view_slow()
        self._view_slow_cache = (gen, soft, time.time(), slow)
        return slow

    def _refresh_slow(self):
        """The slow part worked out in a thread of its own, one at a time."""
        with self._notes_lock:
            if self.__dict__.get("_slow_busy"):
                return
            self._slow_busy = True

        def go():
            try:
                gen, soft = self.__dict__.get("_view_gen", 0), (self.__dict__.get("_view_soft", 0), self.eq.version)
                slow = self._view_slow()
                self._view_slow_cache = (gen, soft, time.time(), slow)
            except Exception:
                log.exception("Atlas page's slow part")
            finally:
                self._slow_busy = False
        threading.Thread(target=go, daemon=True, name="atlas-view").start()

    def _view_fast(self):
        return {
            "settings": self.settings(), "status": {**self.eq.status, **{k: v for k, v in self.status.items()
                                                                        if k not in ("quotes_ts", "ibkr_tried", "lab_tried", "streaks_version")}},
            "paper": self.paper_view(), "live": self.live_book(), "mentor": self.mentor.view(), "market_open": self.market_open(),
            "mails": self.mail_status(), "ibkr": self.ibkr_view(), "notes": self.notes_view(),
        }

    def _view_slow(self):
        with self.eq.lock:
            prepared = self.eq.prepared
        spy = prepared.get("SPY")
        brain = self.brain()
        news = self._get("news", [])
        tests = self.strategy_tests()
        return {
            "picture": equity.picture(prepared), "indices": equity.indices(prepared),
            "technical": equity.technical(spy) if spy and len(spy["c"]) > 260 else None,
            "outlook": equity.outlook(spy, prepared.get("^VIX")) if spy else None,
            "spy_chart": equity.chart(spy) if spy else None,
            "strategies": [{"key": k, **{x: v[x] for x in ("name", "by", "rule")}, "on": self.settings()["strategies"].get(k, True),
                            "brain": {x: (brain.get(k) or {}).get(x) for x in ("params", "old", "val", "tried", "kept", "since")},
                            "test": tests.get(k),
                            "history": ((brain.get(k) or {}).get("history") or [])[-10:]} for k, v in equity.STRATEGIES.items()],
            "learned": sorted((h for b in brain.values() for h in (b.get("history") or [])), key=lambda h: -h["ts"])[:20],
            "livelab": self.livelab.view(), "lanes": self.lane_view(), "quiet": self._quiet_safe(), "audit": self._get("audit"),
            "news": sorted(({**n, "important": important(n)} for n in news), key=lambda n: (not n["important"], -(n.get("ts") or 0)))[:40],
            "news_summary": self._get("news_summary"), "review": (self._get("reviews", []) or [None])[-1],
            "names": NAMES, "stages": equity.STAGES, "defaults": equity.DEFAULTS, "lab": self.lab_view(),
            "streaks": self._get("streaks"), "sizing": self.sizing_view(),
            "research_costs": self.spend.costs(),
            "flow": self.flow_view(),
        }

    def flow_view(self, now=None):
        """The research's map (the owner, 09.11.2026: "are we sure the research runs? it looks stuck. Go over it all and put
        order in the flow: the data, the needs, what exists, what learned over all the past data, and what happens now"):
        each part with its data, what it feeds, when it last did its job, and what holds it. [{"key", "name", "data",
        "feeds", "state": ok / wait / stuck / off, "detail", "last", "error", "needs"}]"""
        now = now or time.time()
        t = dt.datetime.fromtimestamp(now, NY)
        prev = prev_trading_day(t.date())  # (the last trading day that closed before today)
        closed = (t.date() if is_trading_day(t.date()) and t.hour >= 20 else prev).isoformat()  # (the evening's data in by 20:00)
        out = []
        E = self.eq.status or {}
        last = E.get("last_day")
        out.append({"key": "daily", "name": "נתוני מסחר יומיים", "data": f"5 שנים של נרות יום, {E.get('symbols', 0)} מתוך {E.get('of', 0)} מניות ומדדים",
                    "feeds": "אסטרטגיות הסווינג (גם אלה שנכנסות באמצע היום), הסימולציה, המוח והבדיקה מול ההיסטוריה",
                    "state": "stuck" if (E.get("errors") or not last or last < prev.isoformat()) and not E.get("running") else "ok" if last and last >= closed else "wait",
                    "detail": f"היום האחרון: {last or '–'}", "last": E.get("refreshed"), "error": (E.get("errors") or [None])[0],
                    "needs": "מתעדכן לבד כל ערב אחרי הסגירה"})
        b = self.brain()
        kept = [h for k in b.values() for h in (k.get("history") or []) if h.get("kept")]
        tried = sum(int(k.get("tried") or 0) for k in b.values())
        on = self.settings().get("learn_on", True)
        out.append({"key": "brain", "name": "המוח: לומד את כללי האסטרטגיות", "data": "אותן 5 שנים: אימון, אימות, ומבחן נעול שהוא לא רואה",
                    "feeds": "הכללים של כל אסטרטגיה בסימולציה ובכסף אמיתי",
                    "state": "off" if not on else "ok" if self.status.get("learning") else "stuck",
                    "detail": f"{tried:,} ניסיונות, {len(kept)} שינויים שהחזיקו גם באימות", "last": max((h["ts"] for h in kept), default=None),
                    "error": None, "needs": None if on else "כבוי בהגדרות"})
        L = self.lab_view()
        rec = self._get("lab") or {}
        days = rec.get("recorded") or []
        out.append({"key": "minutes", "name": "נרות דקה: הקלטה יומית", "data": "Yahoo: כל יום אחרי הסגירה (ו-30 הימים שלפני)",
                    "feeds": "ניסוי 1 (פריצת פתיחה במניות) וניסוי 2 (המדדים)",
                    "state": "stuck" if L.get("error") else "ok" if days and days[-1] >= prev.isoformat() else "wait",
                    "detail": f"{len(days)} ימי מסחר בסך הכל ({days[0] if days else '–'} עד {days[-1] if days else '–'})",
                    "last": rec.get("ts"), "error": L.get("error"), "needs": None})
        BF = self.backfill.view()
        left = BF.get("left")
        out.append({"key": "backfill", "name": "נרות דקה: ההיסטוריה של אינטראקטיב", "data": f"{backfill.YEARS} שנים אחורה, 100 המניות ו-SPY, QQQ",
                    "feeds": "ניסוי 1 וניסוי 2: פסיקה על שנים של נתוני שוק אמיתיים",
                    "state": "ok" if BF.get("running") else "stuck" if BF.get("stopped") else "off" if not self.settings().get("ibkr_on") else "wait" if left != 0 else "ok",
                    "detail": (f"הורדו {BF.get('done') or 0} ימים" + (f", הכי ישן {BF['oldest']}" if BF.get("oldest") else "")
                               + (f" · נשארו {left}" if left else " · הושלם" if left == 0 else "")
                               + (" · רץ עכשיו" if BF.get("running") else " · רץ רק כשהשוק סגור (לילות וסופי שבוע)")),
                    "last": BF.get("last"), "error": BF.get("stopped") or BF.get("error"),
                    "needs": None if self.settings().get("ibkr_on") else "חיבור לאינטראקטיב"})
        v1 = next((r for r in (rec.get("board") or []) if r.get("variant") == "V1"), {})
        out.append({"key": "exp1", "name": "ניסוי 1: פריצת הפתיחה, על ההיסטוריה", "data": f"{len(rec.get('days') or [])} ימי מסחר",
                    "feeds": "השלב הראשון של כל גרסה (V1–V8)", "state": "ok" if rec.get("days") else "wait",
                    "detail": f"הבסיס V1: {v1.get('trades', 0)} טריידים" + (f", {v1['r_per_trade']:+.2f}R לטרייד" if v1.get("r_per_trade") is not None else ""),
                    "last": rec.get("ts"), "error": None, "needs": None})
        out.append({"key": "exp2", "name": "ניסוי 2: המדדים (SPY, QQQ), על ההיסטוריה", "data": f"{len(rec.get('days2') or [])} ימי מסחר",
                    "feeds": "N0–N5", "state": "ok" if rec.get("days2") else "wait", "detail": "", "last": rec.get("ts"), "error": None, "needs": None})
        LL = self.livelab.view()
        full = [d for d in self._get("livelab_days", []) if d.get("full")]
        linked = bool(self.ibkr and not self.status.get("ibkr_error") and now - (self.status.get("ibkr_ts") or 0) <= self.CONNECTED_WITHIN)
        session = in_session(t, (9, 0), (16, 1))
        PH = {"no_gateway": "אין חיבור לאינטראקטיב", "idle": "מחכה ל-9:00", "ready": "מוכן, סורק ב-9:35", "live": "עוקב בזמן אמת",
              "done": "היום נסגר"}
        out.append({"key": "scanner", "name": "הסורק החי: ניסוי 1 בזמן אמת על כל השוק", "data": "הסורק ונרות הדקה של אינטראקטיב, 9:00–16:01 ניו יורק",
                    "feeds": "השלב השני של כל גרסה (V0–V8: מול פלצבו, 20 ימים ו-300 טריידים לבדיקה הראשונה)",
                    "state": "stuck" if session and not linked else "ok" if session else "wait",
                    "detail": f"{len(full)} ימים מלאים הוקלטו · היום: {PH.get(LL.get('phase'), LL.get('phase') or '–')}",
                    "last": LL.get("ts"), "error": (LL.get("errors") or [None])[-1] if isinstance(LL.get("errors"), list) else None,
                    "needs": None if linked else "חיבור לאינטראקטיב בשעות המסחר (כל יום בלי חיבור הוא יום שלא נספר)"})
        return out

    # The backtest tab's answer, ready before it is asked (the owner, 28.10.2026: it was slow to come up):
    # each answer is kept by everything it depends on (the data, the rules the brain has now, the request),
    # and the tab's first one (the system's rules, every strategy that is on) is worked out in the
    # background whenever any of those changes, so opening the tab takes no time.
    BT_KEEP = 8

    def _bt_key(self, kinds, mode, params):
        kinds = sorted(k for k in kinds or [] if k in equity.STRATEGIES) or sorted(k for k, on in self.settings()["strategies"].items() if on)
        return json.dumps([self.eq.version, kinds, mode, params or {}, self.plans(kinds), self.port()], sort_keys=True, default=str)

    def backtest(self, kinds, mode="system", params=None):
        key = self._bt_key(kinds, mode, params)
        cache = self.__dict__.setdefault("_bt_cache", {})
        if key in cache:
            return cache[key]
        out = self._backtest(kinds, mode, params)
        cache[key] = out
        while len(cache) > self.BT_KEEP:
            cache.pop(next(iter(cache)))
        return out

    def warm_backtest(self):
        """The tab's first answer, worked out ahead (in its own thread; once per change)."""
        if self.__dict__.get("_bt_warming") or not self.eq.prepared.get("SPY"):
            return False
        try:
            if self._bt_key([], "system", {}) in self.__dict__.get("_bt_cache", {}):
                return False
        except Exception:
            return False
        self._bt_warming = True

        def go():
            try:
                self.backtest([], "system", {})
            except Exception as e:
                log.warning("Atlas backtest ahead: %s", e)
            finally:
                self._bt_warming = False
        threading.Thread(target=go, daemon=True, name="atlas-bt-warm").start()
        return True

    def _backtest(self, kinds, mode="system", params=None):
        """The calendar's backtest: the system's rules (the brain's) or the owner's, for one or more strategies
        as one account."""
        kinds = [k for k in kinds or [] if k in equity.STRATEGIES] or [k for k, on in self.settings()["strategies"].items() if on]
        with self.eq.lock:
            prepared = self.eq.prepared
        if not prepared.get("SPY"):
            raise ValueError("עוד אין נתונים: הטעינה הראשונה לוקחת כמה דקות")
        port = self.port()
        if mode == "custom":
            clean = {}
            for k, v in (params or {}).items():
                if k in equity.DEFAULTS or any(k in s["params"] for s in equity.STRATEGIES.values()):
                    clean[k] = v if isinstance(equity.DEFAULTS.get(k), str) else int(float(v)) if k in equity.INTEGERS else float(v)
            if not 0.1 <= clean.get("risk_pct", 1.0) <= 5:
                raise ValueError("סיכון לטרייד: בין 0.1% ל-5%")
            if "regime" in clean and clean["regime"] not in ("off", "primary", "both"):
                raise ValueError("מצב השוק: off / primary / both בלבד")
            if "entry" in clean and clean["entry"] not in equity.ENTRIES:
                raise ValueError("כניסה: open / stop / limit בלבד")
            port = {**port, **{k: clean[k] for k in ("account", "risk_pct", "max_position", "max_open", "regime") if k in clean}}
            plans = {k: {**equity.plan_for(k, clean), **{x: port[x] for x in ("account", "risk_pct", "max_position", "max_open", "regime")}} for k in kinds}
        else:
            plans = self.plans(kinds)
        out = equity.portfolio(prepared, plans, port)
        out["stage"] = equity.stage(out, self.eq.data_ok())
        brain = self.brain()
        # Which rules ran, and when: the brain changes them every few minutes, so a result is stamped.
        out["stamp"] = {"ts": time.time(), "mode": mode, "data_last": prepared["SPY"]["day"][-1],
                        "brain": {k: {x: (brain.get(k) or {}).get(x) for x in ("kept", "tried", "since")} for k in kinds}}
        if mode != "custom" and any((brain.get(k) or {}).get("params") for k in kinds):
            # The same strategies at their default rules, side by side: what the brain's changes are worth.
            d = equity.portfolio(prepared, {k: {**equity.plan_for(k), **{x: port[x] for x in
                                 ("account", "risk_pct", "max_position", "max_open", "regime")}} for k in kinds}, port)
            out["default"] = {"stats": {k: v for k, v in d["stats"].items() if k != "by_year"}, "split": d["split"]}
        return out


def important(n):
    """A headline that matters to the market: the Fed's, or one naming what moves it (and not about a
    household's money or a person's affairs)."""
    t = n.get("title") or ""
    return n.get("source") == "הפד" or bool(IMPORTANT.search(t) and not NOT_MARKET.search(t))


def fetch_intraday(symbol):
    """Today's 5-minute bars and the price now (Yahoo, delayed a few minutes at most)."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1d&interval=5m"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (polybot research)"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read())
    res = data["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    bars = [(ts, q["open"][i], q["high"][i], q["low"][i], q["close"][i]) for i, ts in enumerate(res.get("timestamp") or [])
            if q["close"][i] is not None]
    meta = res.get("meta") or {}
    price = meta.get("regularMarketPrice") or (bars[-1][4] if bars else None)
    if price is None:
        raise ValueError("no price")
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    return {"price": float(price), "ts": time.time(), "bars": bars, "prev_close": float(prev) if prev else None}


def fetch_prev_close(symbol):
    """The close of the session before the one Yahoo shows now (its day's change is from it): the base of a
    position's P&L today."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1d&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (polybot research)"})
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.loads(r.read())
    meta = data["chart"]["result"][0].get("meta") or {}
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    return float(prev) if prev else None


def trading_day(now):
    """The US trading day a moment belongs to, as a New York date: a weekday's, from 4:00 (the pre-market's start) to
    4:00 of the next morning; the hours before 4:00 and the weekend belong to the weekday before. (Holidays aren't
    known since 27.11.2026: a holiday belongs to the trading day before it, as a weekend does.)"""
    t = dt.datetime.fromtimestamp(now, NY)
    d = t.date() - dt.timedelta(days=1 if t.hour < 4 else 0)
    while not is_trading_day(d):
        d -= dt.timedelta(days=1)
    return d.isoformat()


def fetch_day_closes(symbol):
    """A stock's official closes of the last days, {New York date: close}, from Yahoo's daily bars (today's, during the
    session, is the price so far; once it ended, its close)."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=10d&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (polybot research)"})
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.loads(r.read())
    res = data["chart"]["result"][0]
    closes = res["indicators"]["quote"][0]["close"]
    return {dt.datetime.fromtimestamp(ts, NY).date().isoformat(): float(c)
            for ts, c in zip(res.get("timestamp") or [], closes) if c is not None}


def fetch_extended(symbol):
    """The price outside the regular session (pre-market / after-hours), from Yahoo's bars with them: {"price", "ts"}, or
    None when there's no trade outside the session yet."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1d&interval=1m&includePrePost=true"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (polybot research)"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read())
    res = data["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    last = next(((ts, q["close"][i]) for i, ts in reversed(list(enumerate(res.get("timestamp") or []))) if q["close"][i] is not None), None)
    return {"price": float(last[1]), "ts": float(last[0])} if last else None


def session_of(now):
    """The US market's session now (New York time): "pre" 4:00-9:30, "open" 9:30-16:00, "post" 16:00-20:00, else
    "closed" (and the weekend)."""
    t = dt.datetime.fromtimestamp(now, NY)
    if not is_trading_day(t.date()):
        return "closed"
    hm, c = (t.hour, t.minute), close_hm(t.date())
    return "pre" if (4, 0) <= hm < (9, 30) else "open" if hm < c and hm >= (9, 30) else "post" if c <= hm < (20, 0) else "closed"


def fetch_feed(url):
    """An RSS feed's items: title, link, time."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (polybot research)"})
    with urllib.request.urlopen(req, timeout=15) as r:
        root = ET.fromstring(r.read())
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        when = item.findtext("pubDate")
        ts = None
        if when:
            try:
                ts = dt.datetime.strptime(when.strip()[:31].replace("GMT", "+0000"), "%a, %d %b %Y %H:%M:%S %z").timestamp()
            except ValueError:
                ts = None
        if title:
            out.append({"title": title, "link": link, "ts": ts})
    return out


def ask_claude(system, prompt, max_tokens=1500):
    import anthropic
    client = anthropic.Anthropic()
    resp = client.messages.create(model=MODEL, max_tokens=max_tokens, system=system,
                                  messages=[{"role": "user", "content": prompt}])
    return "".join(getattr(b, "text", "") for b in resp.content).strip()
