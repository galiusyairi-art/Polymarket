"""Semi-automatic trading in the radar (the owner & advisor's spec of 17.12.2026, to deploy 18.12.2026).

The owner arms a stock (a checkbox by its chart); the bot then takes a long on the first floor (▲) that LOCKS on the
trigger timeframe after the arming, its stop IBKR's own STP a little under that floor, and (Auto-Exit) closes on the
first ceiling (▼) that locks after the entry. (1.593, the owner 18.12.2026) With shorts on, a ceiling enters a short the
same way, its stop a little over the ceiling, closed on the next floor; never a flip on one mark (the mark that closes a
position is not an entry). The owner adds and closes from the positions table.

Execution:
- SIM (the default, and again after every restart): the same decisions, filled in the shadow on IBKR's live bid / ask
  (an entry or an add at the ask, a close at the bid, the stop when the bid reaches it). No order is sent.
- LIVE (the owner's explicit confirmation): through the radar's trading mode (radar_trade.RadarTrade) and its own IBKR
  connection: the entry a marketable limit ask + max(3c, 0.15%) with its STP in one bracket, what didn't fill in 5 s
  cancelled (a short: the bid minus the same, only when IBKR lends the stock easily); an add the same way, the stop
  resized to every share; the close the 1.582 atomic close (the stop cancelled and confirmed first, then exactly the
  shares still held: never past zero).

Never: a future (stocks only), a second entry while a position or an entry is open on the stock, a floor that was on
the chart before the arming, an entry 09:30-09:40 New York (unless the owner allows it) or after 15:55 (every stock is
disarmed then), more than max_open positions, or anything once the day's loss (realised and open) reaches the kill line.
The armed state and the mode live in memory only: a restart starts with nothing armed and SIM. The trigger's timeframe
is its own setting, never the chart the owner is looking at.

Every entry, add, exit (ceiling, stop, the owner's close) is written to semi_auto_trades.csv beside the store.
"""
import csv
import datetime as dt
import json
import logging
import math
import os
import threading
import time

from . import radar as rd
from . import radar_trade as rt
from .locktime import TimedLock

log = logging.getLogger("polybot")

DEFAULTS = {"entry_usd": 4000.0, "tf": "1m", "preset": "balanced", "spring": True, "auto_exit": True, "single_shot": True,
            "cooldown": 300.0, "max_open": 4, "kill": -300.0, "block_open": True, "shorts": True,
            "sides": None,
            # (1.605, the owner: "סטופ נגרר ב-SIM"; the team's design + the chaos review) a SIM position's stop trails the
            #  bid (a long) / the ask (a short) by the entry's own stop %, ratchet only; frozen per position at its entry;
            #  LIVE ignores it. Off by default: the research card's shadow twin measures it either way
            "trail": False,
            # (1.611, the owner 21.12.2026: "צ'ק בוקס - לא משנה אם לייב או סים - שאם הוא מסומן הוא נכנס רק לאיתותים
            #  האיכותיים") the robot's own entries only on a mark of signal quality >= quality_min %; a mark not scored
            #  yet is looked at again while fresh. Off by default (the score is not calibrated yet: 28.12)
            "quality_only": False, "quality_min": 60,
            # (1.612, the owner 21.12.2026: "תשים תמיד טייק פרופיט של 3 אחוז ... גם בסים וגם בלייב") a take-profit at the
            #  entry's price + tp_pct (a long; - for a short), SIM and LIVE; fixed at the entry (an add resizes it, LIVE and
            #  SIM alike, never moves it). The opposite mark, the stop or the owner's close may end the trade first
            "tp_on": True, "tp_pct": 3.0,
            # (1.612, the owner: "סגירה אוטומטית של כל הפוזיציות לפני סוף היום. גם בסים וגם בלייב") every position of
            #  Semi's closed eod_min minutes before the close (a half day's too); no entry from then
            "eod_close": True, "eod_min": 5,
            # (1.613, the owner 21.12.2026: "לא תשאיר ככה", to "positions opened by hand in the trading mode are not
            #  closed at the end of the day") with eod_close, the trading mode's own open positions (opened by hand) closed
            #  at the same minute too, by its own close (its stop and its target cancelled first)
            "eod_manual": True}
TFS = ("1m", "5m")
PRESETS = ("sensitive", "balanced", "strict")
STOP_MIN_PCT, STOP_MAX_PCT = 0.20, 3.0  # the stop's distance under the price, held to this
BUFFER_MIN, BUFFER_PCT = 0.03, 0.0015  # the entry's limit: ask + max(3c, 0.15%)
FILL_WAIT = 5.0
EVERY = 4.0  # seconds between two looks at an armed stock's chart
OPEN_BLOCK_M = 10  # minutes after 9:30 with no automatic entry (block_open)
DISARM_BEFORE = 5  # minutes before the close every stock is disarmed (earlier when the end-of-day close is earlier)
TP_MIN, TP_MAX = 0.5, 20.0  # (1.612) the take-profit's percent
FEE_WAIT = 30.0  # (1.612) seconds a closed LIVE trade's exit waits for IBKR's commission reports before it is written
EOD_RETRY = 10.0  # (1.612) seconds between two tries of the end-of-day close of the same stock
EOD_LAST = 30.0  # (1.613) seconds before the close: the LIVE positions still held said to the owner
EXIT_MATCH = 180.0  # (1.613: a LIVE exit card matched to its trade: closed within 3 minutes of the ledger's exit)
QUOTE_STALE = 15.0  # seconds: a bid / ask older than this is no price for SIM
# (1.600, the owner: "רק שורטים, רק לונגים, 2 הצדדים": which marks an armed stock enters on; None: as "shorts" said)
SIDES = {"both": ("floor", "ceiling"), "long": ("floor",), "short": ("ceiling",)}


def sides_of(S):
    """The marks the robot enters on by itself (an arming): the owner's choice; a click on a mark ignores it."""
    v = S.get("sides")
    if v not in SIDES:
        v = "both" if S.get("shorts") else "long"
    return SIDES[v]


LEND_EVERY = 300.0  # seconds between two reads of IBKR's lending answer for an armed stock (the shadow's shorts)
ARM_BACK = 30.0  # (the owner 18.12.2026) a mark locked up to this many seconds before the arming still enters
QUALITY_MINS = (60, 85)  # (1.611: the owner's scale: 60-85 orange, 85+ green)
FRESH = 15.0  # (the chaos review) seconds past its lock a floor may still be taken: after a stall / an outage, never
QUALITY_WAIT = EVERY  # (a mark not scored yet: another look only when it would still be fresh then)
CSV_NAME = "semi_auto_trades.csv"
CSV_COLS = ("ts", "time_ny", "mode", "sym", "event", "qty", "price", "total_qty", "avg", "trigger_tf", "preset", "floor_level",
            "stop_px", "adds_count", "exit_reason", "commission", "pnl", "note", "side", "source", "trail", "alt_kind",
            "alt_px", "alt_pnl", "dragged")
# (1.605, the SIM trailing stop's card: each SIM exit also writes its twin's: the same position under the other stop
#  ("trail" when the position's own was static, "static" when it trailed), alt_px / alt_pnl its exit; dragged: 1 when
#  the owner moved the stop by hand (the twin's results reported apart for those))
# (1.605, the owner & advisor 18.12.2026: an entry's source, "armed" (the robot on an armed stock's mark) or "flame" (his
#  click on the flame / the blinking mark); the trading mode's own entries are not in this ledger: "trade_mode")


def entry_limit(ask):
    """The entry's / an add's marketable limit: the ask plus max(3c, 0.15% of it), to the cent."""
    return round(ask + max(BUFFER_MIN, ask * BUFFER_PCT), 2)


def short_limit(bid):
    """(1.593) A short's entry / add: the bid minus max(3c, 0.15% of it), to the cent."""
    return round(max(0.01, bid - max(BUFFER_MIN, bid * BUFFER_PCT)), 2)


def limit_of(action, bid, ask):
    """The trading mode's limit_fn: a buy at entry_limit(ask), a sale (a short) at short_limit(bid)."""
    return entry_limit(ask) if action == "BUY" else short_limit(bid)


def stop_of(level, tol, ref, side="long"):
    """A long's stop under its floor: level - tol, rounded down to the cent, its distance under the bid held to
    0.20%-3.0%. (1.593) A short's over its ceiling: level + tol, rounded up, its distance over the ask held the same.
    (price, pct) or None when the price is already past it (the mark broke before the entry)."""
    if not ref or ref <= 0:
        return None
    if side == "short":
        raw = math.ceil((float(level) + float(tol or 0)) * 100 - 1e-9) / 100
        if raw <= ref:
            return None
        pct = (raw - ref) / ref * 100
        held = min(STOP_MAX_PCT, max(STOP_MIN_PCT, pct))
        if abs(held - pct) > 1e-9:
            raw = math.ceil(ref * (1 + held / 100) * 100 - 1e-9) / 100
            pct = (raw - ref) / ref * 100
        return raw, round(pct, 3)
    raw = math.floor((float(level) - float(tol or 0)) * 100 + 1e-9) / 100
    if raw >= ref:
        return None
    pct = (ref - raw) / ref * 100
    held = min(STOP_MAX_PCT, max(STOP_MIN_PCT, pct))
    if abs(held - pct) > 1e-9:
        raw = math.floor(ref * (1 - held / 100) * 100 + 1e-9) / 100
        pct = (ref - raw) / ref * 100
    return raw, round(pct, 3)


def trail_step(side, stop, ref, pct, mark):
    """(1.605) A trailing stop's step: the best price seen (mark: the highest bid of a long, the lowest ask of a short)
    updated with ref (the bid / ask now), the stop moved to pct% from it, toward the price only (a ratchet).
    (stop, mark)."""
    if not ref or ref <= 0 or not pct:
        return stop, mark
    if side == "short":
        mark = min(mark, ref) if mark else ref
        cand = math.ceil(mark * (1 + pct / 100) * 100 - 1e-9) / 100
        return (min(stop, cand) if stop else cand), mark
    mark = max(mark or 0, ref)
    cand = math.floor(mark * (1 - pct / 100) * 100 + 1e-9) / 100
    return max(stop or 0, cand), mark


def quote_ok(q):
    """(1.605, the chaos review) A quote a trailing stop may follow: a bid and an ask, the bid under the ask, the spread
    under 2% of the price (a stale or crossed book never moves a stop)."""
    b, a = (q or {}).get("bid"), (q or {}).get("ask")
    return bool(b and a and 0 < b < a and (a - b) / a < 0.02)


def fees_done(r):
    """(1.612) Every execution of a trade has IBKR's commission on it."""
    execs = set(r.get("execs") or [])
    return execs <= {e.get("exec") for e in r.get("events") or [] if e.get("kind") == "fee"}


def tp_of(side, avg, S):
    """(1.612) The take-profit's price: the entry's price + tp_pct (a long), - (a short); None when it is off."""
    if not S.get("tp_on") or not avg:
        return None
    k = float(S.get("tp_pct") or 3.0) / 100
    return round(avg * (1 + k) if side == "long" else avg * (1 - k), 2)


def side_of(p):
    return "short" if (p or {}).get("side") == "short" else "long"


def mark_px(q, side):
    """What a position is worth now: a long at the bid, a short at the ask (what buying it back costs)."""
    return q.get("bid") if side == "long" else q.get("ask")


def pnl_of(side, avg, px, qty):
    return (px - avg) * qty if side == "long" else (avg - px) * qty


class RadarSemi:
    KEYS = tuple(DEFAULTS)

    def __init__(self, atlas, radar, trade, clock=time.time):
        self.atlas, self.radar, self.trade, self.clock = atlas, radar, trade, clock
        if trade is not None and hasattr(trade, "on_alert"):
            trade.on_alert = self._alert  # (1.604: a move refused late by IBKR, a red toast)
        self.lock = TimedLock("semi")  # (1.597: its long holds and waits in ?view=perf; an RLock underneath)
        self.mode = "SIM"  # (memory only: SIM after every restart)
        self.armed = {}  # sym -> {"ts", "tf", "preset", "spring", "seen": set of (ts, side)}
        self.watch = {}  # sym -> {"since", "seen"}: an open position's ceilings already on the chart
        self.cool = {}  # sym -> until when no new entry (single_shot off)
        self.busy = {}  # sym -> what is on its way (LIVE: an order thread)
        self.taking = set()  # (1.598) stocks entered by the owner's click on a mark (take): not armed, still sent
        self.alerts = []  # (1.598) a LIVE entry refused at the send: the page says it in a toast ({"ts", "sym", "why"})
        self.taken = []  # (1.598) (sym, ts, side) of the marks entered on: never a second time (the flame, the robot)
        self.killed = None  # {"day", "why", "at"}
        self.disarmed_day = None  # (the 15:55 disarm, once a day)
        self.last_look = {}  # sym -> when its chart was last read
        self.skips = []  # [(ts, sym, why)]: the last reasons an armed trigger did nothing
        self.known_live = {}  # trade id -> sym, open at the last look (to see one closed by its stop)
        self.sync = False  # (tests: the LIVE orders on the caller's thread)
        self._pre = threading.local()  # (1.599, S5: the charts the loop read before taking the lock, its own thread's only)
        self.lend = {}  # sym -> (when, IBKR's shortable answer or None): the shadow's shorts on the live rule (1.593)
        path = getattr(getattr(atlas, "store", None), "path", None)
        self.csv_path = os.path.join(os.path.dirname(os.path.abspath(path)), CSV_NAME) if path else None

    # ---------- settings ----------
    def settings(self):
        S = dict(DEFAULTS)
        S.update({k: v for k, v in (self.atlas._get("radar_semi") or {}).items() if k in DEFAULTS})
        return S

    def set(self, **kw):
        S = self.settings()
        old = {k: S[k] for k in ("tf", "preset", "spring")}
        for k, v in kw.items():
            if v is None or k not in DEFAULTS:
                continue
            if k == "entry_usd":
                v = float(v)
                cap = float(self.trade.settings().get("cap") or 50000)
                if not 100 <= v <= min(50000, cap):
                    raise ValueError(f"סכום כניסה בין $100 ל-${min(50000, cap):,.0f} (תקרת הוראה של מצב המסחר)")
            elif k == "tf":
                if v not in TFS:
                    raise ValueError("טווח הטריגר: 1m או 5m")
            elif k == "preset":
                if v not in PRESETS:
                    raise ValueError("רגישות לא מוכרת")
            elif k in ("spring", "auto_exit", "single_shot", "block_open", "shorts", "trail", "quality_only", "tp_on",
                       "eod_close", "eod_manual"):
                v = bool(v)
            elif k == "sides":
                if v not in SIDES:
                    raise ValueError("כיוון לא מוכר: לונגים, שורטים או שני הצדדים")
                S["shorts"] = v != "long"  # (kept in step: the page's LIVE warning reads it)
            elif k == "max_open":
                v = int(v)
                if not 1 <= v <= 12:
                    raise ValueError("מקסימום פוזיציות בין 1 ל-12")
            elif k == "kill":
                v = -abs(float(v))
                if not -50000 <= v <= -10:
                    raise ValueError("קו ההפסד היומי בין $10 ל-$50,000")
            elif k == "cooldown":
                v = max(300.0, float(v))
            elif k == "tp_pct":
                v = round(float(v), 2)
                if not TP_MIN <= v <= TP_MAX:
                    raise ValueError(f"טייק פרופיט בין {TP_MIN:g}% ל-{TP_MAX:g}%")
            elif k == "eod_min":
                v = int(v)
                if not 1 <= v <= 30:
                    raise ValueError("סגירה לפני סוף היום: בין דקה ל-30 דקות לפני הסגירה")
            elif k == "quality_min":
                v = int(v)
                if v not in QUALITY_MINS:
                    raise ValueError("סף האיכות: 60% או 85%")
            S[k] = v
        self.atlas._set("radar_semi", S)
        if "kill" in kw and kw["kill"] is not None:
            with self.lock:  # (the new line counts at once, not at the next look)
                self._kill_check(self.clock(), S)
        if any(S[k] != old[k] for k in old):
            # (a trigger changed: what is armed is re-armed on the new one, its marks of now never counted)
            for sym in list(self.armed):
                self.arm(sym, True)
        return S

    def set_mode(self, mode, confirm=False):
        if mode not in ("SIM", "LIVE"):
            raise ValueError("מצב לא מוכר")
        if mode == "LIVE" and not confirm:
            raise ValueError("כסף אמיתי רק באישור")
        if mode == "LIVE" and not self.trade.settings().get("on"):
            raise ValueError("מצב המסחר של הרדאר כבוי בהגדרות")
        with self.lock:
            # (the mode is the next entry's: a position open keeps its own, SIM in the shadow, LIVE at IBKR)
            self.mode = mode
        return {"ok": True, "mode": self.mode}

    # ---------- arming ----------
    def _is_future(self, sym):
        roots = {r for r, _ in getattr(rd, "FUT_ROOTS", ())}
        return sym in roots or any(sym.startswith(r) and len(sym) > len(r) and not sym.isalpha() for r in roots)

    def _chart(self, sym, S, now):
        got = (getattr(self._pre, "charts", None) or {}).get((sym, S["tf"], S["preset"], S["spring"]))
        if got is not None:  # (read by this loop's look a moment ago, with no lock of ours held)
            return got
        with self.radar.lock:
            return self.radar.chart(sym, S["tf"], S["preset"], S["spring"], 0, now)

    def _due(self, now):
        """(1.599, S5 of the speed team) The charts this look will read: the armed stocks' and the open positions' that
        are due, the same conditions as _floor / _ceiling. Read under the lock (a moment), the charts then read without it."""
        S = self.settings()
        if rd.session_state(now, False) != "open":
            return []
        out = []
        for sym, a in list(self.armed.items()):
            if now - self.last_look.get(sym, 0) >= EVERY:
                out.append((sym, {**S, "tf": a["tf"], "preset": a["preset"], "spring": a["spring"]}))
        if S["auto_exit"]:
            for sym, pos in self._open_positions().items():
                w = self.watch.get(sym)
                if sym in self.busy or (w and w.get("exit")):
                    continue
                if w and w.get("ok") and now - self.last_look.get(("x", sym), 0) < EVERY:
                    continue
                out.append((sym, self._cfg(pos, S)))
        return out

    def arm(self, sym, on):
        sym = str(sym or "").upper()
        now = self.clock()
        if not on:
            with self.lock:
                self.armed.pop(sym, None)
            return {"ok": True, "armed": False}
        if self._is_future(sym):
            raise ValueError("חצי-אוטומטי רק במניות (לא חוזים עתידיים)")
        if sym not in (self.radar.settings().get("symbols") or []):
            raise ValueError("המניה לא ברשימת הרדאר")
        if self.killed and self.killed.get("day") == self._day(now):
            raise ValueError(f"נעצר להיום: {self.killed['why']}")
        if self._minute(now) >= self._close_m(now) - self._cut():
            raise ValueError(f"אחרי {self._hm(self._close_m(now) - self._cut())} ניו יורק: מסמנים מחר לפני הפתיחה או במהלך המסחר")
        S = self.settings()
        ch = self._chart(sym, S, now)  # (its marks of now: never a trigger)
        if ch.get("error"):
            raise ValueError(f"הגרף לא נקרא: {ch['error']}")
        # (1.593, the owner: "אם אני עושה arm ב-30 שניות הראשונות שאחרי הסימון רצפה או תקרה - זה עדיין נכנס": the
        #  newest floor / ceiling locked up to ARM_BACK seconds ago is left unseen, taken at the next look on the usual
        #  conditions (the live feed, the stop's side of the price, the limits, the blocks), within FRESH of the arming)
        sides = sides_of(S)
        sigs = ch.get("signals") or []
        back = [s for s in sigs if s["side"] in sides and 0 <= now - s.get("at", 0) <= ARM_BACK]
        back = max(back, key=lambda s: (s["ts"], s["side"] == "floor")) if back else None
        with self.lock:
            self.armed[sym] = {"ts": now, "tf": S["tf"], "preset": S["preset"], "spring": S["spring"],
                               "seen": {(s["ts"], s["side"]) for s in sigs} - ({(back["ts"], back["side"])} if back else set()),
                               "back": (back["ts"], back["side"]) if back else None}
            self.last_look[sym] = now - EVERY if back else now  # (a mark just behind: looked at, at once)
        if "ceiling" in sides_of(S) and self.mode == "SIM":
            self._lend_look(sym, now)  # (ready before the first ceiling)
        out = {"ok": True, "armed": True, "ts": now}
        if back:
            out["back"] = {"side": back["side"], "ago": round(now - back["at"], 1), "level": back.get("level")}
        return out

    def take(self, sym, ts, side, expect=None, now=None):
        """(1.598, the owner: "לחיצה על האייקון או על השורה המהבהבת תכניס אותי לטרייד גם אם אני לא arm שם") The floor /
        ceiling he clicked, within ARM_BACK seconds of its lock, entered now, once, on the usual conditions (IBKR's live
        feed, the stop on the right side of the price, the marketable limit, the day's guards, one order at a time); the
        stock is not armed by it. {"ok", "mode", "entered" (SIM) | "sent" (LIVE)}; ValueError with why when not."""
        sym = str(sym or "").upper()
        now = now or self.clock()
        if expect and expect != self.mode:  # (the page showed SIM and the robot is LIVE, or back: never a surprise order)
            raise ValueError("מצב הרובוט השתנה מאז שהדף צויר (SIM / LIVE): לרענן ולנסות שוב")
        if side not in ("floor", "ceiling"):
            raise ValueError("סימון לא מוכר")
        try:
            ts = int(float(ts))
        except (TypeError, ValueError):
            raise ValueError("סימון לא מוכר")
        if (sym, ts, side) in self.taken:
            raise ValueError("כבר נכנסו על הסימון הזה: לא פעמיים")
        if self._is_future(sym):
            raise ValueError("חצי-אוטומטי רק במניות (לא חוזים עתידיים)")
        if sym not in (self.radar.settings().get("symbols") or []):
            raise ValueError("המניה לא ברשימת הרדאר")
        S = self.settings()  # (1.600, the owner: a click enters what was clicked, whatever the long / short choice says)
        if rd.session_state(now, False) != "open":
            raise ValueError("השוק סגור: אין כניסה")
        ch = self._chart(sym, S, now)
        if ch.get("error"):
            raise ValueError(f"הגרף לא נקרא: {ch['error']}")
        sides = ("floor", "ceiling")  # (a newer mark of either side: this one is no longer the stock's latest)
        sigs = ch.get("signals") or []
        f = next((x for x in sigs if int(x["ts"]) == ts and x["side"] == side), None)
        if f is None:
            raise ValueError("הסימון כבר לא בגרף של החצי-אוטומטי (הטווח והרגישות שלו)")
        age = now - (f.get("at") or 0)
        if not 0 <= age <= ARM_BACK:
            raise ValueError(f"עברו {int(age)} שניות מהסימון: מאוחר מדי (עד {ARM_BACK})")
        if any(x["side"] in sides and x["ts"] > f["ts"] for x in sigs):
            raise ValueError("יש כבר סימון חדש יותר במניה")
        if ((ch.get("feed") or {}).get("badge") or "live") != "live":
            raise ValueError("הגרף לא חי מ-IBKR (Yahoo / מושהה): לא נכנסים")
        if self.mode == "SIM" and side == "ceiling" and not (self.lend.get(sym) or (None, None))[1]:
            try:  # (a stock never armed has no lending answer yet: read now, the shadow shorts only what LIVE could)
                gw = self.trade._gw()
                got = gw.shortable(sym) if gw is not None and hasattr(gw, "shortable") else None
                if got:
                    self.lend[sym] = (self.clock(), got)
            except Exception as e:
                log.warning("Radar semi: shortable %s: %s", sym, e)
        with self.lock:
            if expect and expect != self.mode:  # (again under the lock: switched from another tab meanwhile)
                raise ValueError("מצב הרובוט השתנה מאז שהדף צויר (SIM / LIVE): לרענן ולנסות שוב")
            if (sym, ts, side) in self.taken:
                raise ValueError("כבר נכנסו על הסימון הזה: לא פעמיים")
            if self.mode == "LIVE" and (any(v == "entry" for v in self.busy.values()) or getattr(self.trade, "_busy", None)):
                raise ValueError("הוראה אחרת של הרדאר בדרך: לנסות שוב בעוד רגע")
            opn = self._open_positions()
            if sym in opn or sym in self.busy:
                raise ValueError("כבר בפוזיציה / הוראה בדרך במניה")
            why = self._entry_blocked(sym, now, S, opn)
            if why:
                raise ValueError(why)
            a = self.armed.get(sym)
            if a is not None:  # (armed too: the robot never takes the same mark again)
                a["seen"].add((f["ts"], f["side"]))
            self.taking.add(sym)
            n = len(self.alerts)
            try:
                started = self._enter(sym, f, now, S, {"tf": S["tf"], "preset": S["preset"], "spring": S["spring"],
                                                       "source": "flame"})
            finally:
                if self.mode == "SIM" or sym not in self.busy:  # (LIVE on its way: its thread lets go of it)
                    self.taking.discard(sym)
            why = next((w for t, x, w in reversed(self.skips) if x == sym and t >= now), None)
            if not started:  # (the chaos review: never "sent" for what wasn't)
                raise ValueError(why or "לא נכנס")
            if self.mode == "SIM":
                p = self._sim().get(sym) or {}
                return {"ok": True, "mode": "SIM", "entered": True, "side": side_of(p) if p else None, "qty": p.get("qty"),
                        "price": p.get("avg")}
            if self.sync and len(self.alerts) > n and sym not in self._open_positions():  # (tests: the send ran here)
                raise ValueError(self.alerts[-1]["why"])
            return {"ok": True, "mode": "LIVE", "sent": True, "side": "long" if side == "floor" else "short"}

    def disarm_all(self, why="כיבוי הכול"):
        with self.lock:
            n = len(self.armed)
            self.armed.clear()
            self.taking.clear()  # (1.598: a click on its way stopped too)
        if n:
            log.warning("Radar semi: %d disarmed (%s)", n, why)
        return {"ok": True, "disarmed": n}

    # ---------- time ----------
    @staticmethod
    def _day(now):
        return rd.ny(now).date().isoformat()

    @staticmethod
    def _minute(now):
        d = rd.ny(now)
        return d.hour * 60 + d.minute

    def _close_m(self, now):
        d = rd.ny(now).date()
        h, m = rd.close_hm(d)
        return min(rd.CLOSE_M, h * 60 + m)

    # ---------- the books ----------
    def _sim(self):
        return dict(self.atlas._get("radar_semi_sim") or {})

    def _sim_save(self, book):
        self.atlas._set("radar_semi_sim", book)

    def _live_ids(self):
        return list(self.atlas._get("radar_semi_live") or [])

    def source_of(self, tid):
        """(1.605) A radar trade's entry source: "armed" / "flame" (the semi robot's), "trade_mode" (the trading mode's own
        buttons), or "semi" (the robot's, from before the source was kept)."""
        src = (self.atlas._get("radar_semi_src") or {}).get(str(tid))
        return src or ("semi" if tid in set(self._live_ids()) else "trade_mode")

    def _live_rows(self, open_only=True):
        ids = self._live_ids()
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        where = f"WHERE id IN ({marks})" + (" AND status IN ('sending', 'open')" if open_only else "")
        return self.trade._rows(where, tuple(ids))

    def _open_positions(self):
        """{sym: position} of the semi-automatic book, both modes: SIM the shadow's, LIVE the radar's rows of ours (a
        LIVE position stays managed, its ceiling and its stop, after a restart puts the next entry back on SIM)."""
        out = {r["sym"]: dict(r, mode="LIVE") for r in self._live_rows()}
        out.update({s: dict(p, mode="SIM") for s, p in self._sim().items() if p.get("qty", 0) > 0})
        return out

    def _where(self, sym):
        """"SIM", "LIVE" or None: where this stock's position is (the owner's buttons and the ceiling go there)."""
        p = self._sim().get(sym)
        if p and p.get("qty"):
            return "SIM"
        row = self.trade.open_row(sym)
        if row and row["id"] in self._live_ids():  # (the owner's own radar trade: never the semi table's buttons)
            return "LIVE"
        return None

    def _quote(self, sym, now):
        q = self.trade._quote(sym)
        at = q.get("quote_at") or q.get("at")
        if not q.get("bid") or not q.get("ask") or not at or now - at > QUOTE_STALE:
            return None
        return q

    # ---------- the day's result and the kill line ----------
    def day_pnl(self, now, mode=None):
        """The day's result, realised and open: the mode of the next entry (the kill line's), or "SIM" / "LIVE"."""
        mode = mode or self.mode
        day = self._day(now)
        if mode == "SIM":
            st = self.atlas._get("radar_semi_sim_day") or {}
            real = float(st.get("realised") or 0.0) if st.get("day") == day else 0.0
            upl = 0.0
            for sym, p in self._sim().items():
                q, sd = self.trade._quote(sym), side_of(p)
                if p.get("qty") and mark_px(q, sd):
                    upl += pnl_of(sd, p["avg"], mark_px(q, sd), p["qty"])
            return real + upl
        total = 0.0
        for r in self._live_rows(open_only=False):
            if r["status"] in ("sending", "open"):
                q, sd = self.trade._quote(r["sym"]), side_of(r)
                if r.get("qty") and r.get("avg") and mark_px(q, sd):
                    total += pnl_of(sd, r["avg"], mark_px(q, sd), r["qty"])
                total -= rt.fees_of(r)  # (1.612: as IBKR counts it: the commissions paid so far)
            elif r.get("closed") and self._day(r["closed"]) == day and r.get("pnl") is not None:
                total += float(r["pnl"])
        return total

    def _sim_realised(self, now, pnl):
        day = self._day(now)
        st = self.atlas._get("radar_semi_sim_day") or {}
        if st.get("day") != day:
            st = {"day": day, "realised": 0.0}
        st["realised"] = round(float(st.get("realised") or 0.0) + pnl, 2)
        self.atlas._set("radar_semi_sim_day", st)

    # ---------- the loop ----------
    def tick(self, now=None):
        """Every two seconds (the radar's loop): the day's guards, the SIM stops, a stop that closed a LIVE position, the
        ceilings of the open positions, then the floors of the armed stocks. Under the lock (the SIM book and the busy
        marks shared with the owner's buttons); a stock's failure never stops the others'."""
        now = now or self.clock()
        # (1.599, S5 of the speed team: the charts read with no lock of ours held, so the owner's buttons (close, add, a
        #  stop dragged) never wait behind a chart being read; then the lock, for the decisions, on what was just read)
        charts = {}
        try:
            with self.lock:
                due = self._due(now)
            for sym, C in due:
                key = (sym, C["tf"], C["preset"], C["spring"])
                if key in charts:
                    continue
                try:
                    with self.radar.lock:
                        charts[key] = self.radar.chart(sym, C["tf"], C["preset"], C["spring"], 0, now)
                except Exception as e:
                    log.warning("Radar semi: chart %s: %s", sym, e)
        except Exception as e:
            log.warning("Radar semi: the look's charts: %s", e)
        self._pre.charts = charts
        try:
            with self.lock:
                self._tick(now)
        finally:
            self._pre.charts = None

    def _tick(self, now):
        S = self.settings()
        state = rd.session_state(now, False)
        m = self._minute(now)
        day = self._day(now)
        if self.armed and m >= self._close_m(now) - self._cut(S):  # (an arm before the open stays for the session)
            self.disarm_all(f"{self._hm(self._close_m(now) - self._cut(S))} ניו יורק")
        gone = [x for x in self.armed if x not in (self.radar.settings().get("symbols") or [])]
        for x in gone:  # (taken off the watchlist: disarmed)
            self.armed.pop(x, None)
        if state == "open":
            self._sim_stops(now, S)  # (the shadow's stops on the session's live bid only)
        self._live_closed(now, S)
        self._kill_check(now, S)
        if state != "open":
            return
        if S.get("eod_close") and m >= self._close_m(now) - int(S.get("eod_min") or 5):
            self._eod(now, S)
            return  # (no exit on a mark and no entry from then: every position is closing)
        opn = self._open_positions()
        for sym in list(opn):
            try:
                self._ceiling(sym, opn[sym], now, S)
            except Exception as e:
                self._skip(now, sym, f"יציאה בתקרה: {e}"[:200])
                log.warning("Radar semi: ceiling %s: %s", sym, e)
        for sym in list(self.armed):
            try:
                self._floor(sym, now, S, opn)
            except Exception as e:
                self._skip(now, sym, f"רצפה: {e}"[:200])
                log.warning("Radar semi: floor %s: %s", sym, e)

    def _marks(self, sym, now, S):
        try:
            ch = self._chart(sym, S, now)
        except Exception as e:
            log.warning("Radar semi: chart %s: %s", sym, e)
            return None
        return None if ch.get("error") else ch

    def _lend_look(self, sym, now):
        """(1.593, the chaos review) IBKR's lending answer for an armed stock, read on its own thread (it can take seconds:
        never the radar's loop), every LEND_EVERY: SIM shorts only what LIVE could. Market data only, no order."""
        c = self.lend.get(sym)
        if c is not None and (c[0] is None or now - c[0] < LEND_EVERY):
            return
        self.lend[sym] = (None, c[1] if c else None)  # (on its way)

        def look():
            try:
                gw = self.trade._gw()
                got = gw.shortable(sym) if gw is not None and hasattr(gw, "shortable") else None
            except Exception as e:
                got = None
                log.warning("Radar semi: shortable %s: %s", sym, e)
            self.lend[sym] = (self.clock(), got)
        th = threading.Thread(target=look, daemon=True, name="radar-semi-lend")
        if self.sync:
            th.run()
        else:
            th.start()

    def _sim_lend_why(self, sym, qty):
        c = self.lend.get(sym)
        s = c[1] if c else None
        if not s:
            return "צל: אין עדיין תשובה מ-IBKR אם משאילה את המניה: לא נכנסים לשורט"
        if s["tick"] <= rt.SHORT_EASY:
            return f"IBKR לא משאילה את {sym} בקלות (shortable {s['tick']:g}): גם בצל לא נכנסים לשורט"
        if s.get("shares") is not None and s["shares"] < qty:
            return f"IBKR משאילה רק {s['shares']:g} מניות של {sym}: גם בצל לא נכנסים"
        return None

    def _skip(self, now, sym, why):
        self.skips = (self.skips + [(now, sym, why)])[-30:]

    def _floor(self, sym, now, S, opn):
        a = self.armed.get(sym)
        if a is None or now - self.last_look.get(sym, 0) < EVERY:
            return
        self.last_look[sym] = now
        if "ceiling" in sides_of(S) and self.mode == "SIM":
            self._lend_look(sym, now)
        ch = self._marks(sym, now, {**S, "tf": a["tf"], "preset": a["preset"], "spring": a["spring"]})
        if ch is None:
            return
        period = rd.TFS[a["tf"]]
        new = [s for s in ch.get("signals") or [] if (s["ts"], s["side"]) not in a["seen"]]
        for s in new:
            a["seen"].add((s["ts"], s["side"]))
        # (1.593, the owner 18.12.2026: "גם שורט זה בסדר להכנס": a ceiling enters a short, when shorts are on)
        sides = sides_of(S)  # (1.600: only longs, only shorts, or both, the owner's choice)
        back = a.get("back")
        floors = [s for s in new if s["side"] in sides and (s["ts"] + period > a["ts"] - rd.LOCK_GRACE
                                                           or (s["ts"], s["side"]) == back)]
        if not floors:
            return
        f = max(floors, key=lambda s: (s["ts"], s["side"] == "floor"))
        nm = "רצפה" if f["side"] == "floor" else "תקרה"
        if (f["ts"], f["side"]) == back:  # (the mark just before the arming: taken only within FRESH of the arming)
            late = now - a["ts"]
            if late > FRESH:
                self._skip(now, sym, f"{nm} מלפני הסימון ({int(late)} שניות אחרי הסימון): לא נכנסים")
                return
        else:
            late = now - (f["ts"] + period) - rd.LOCK_GRACE
            if late > FRESH:  # (a stall, an outage, history read again: a mark of minutes ago is no trigger)
                self._skip(now, sym, f"{nm} ישנה ({int(late + rd.LOCK_GRACE)} שניות אחרי הנר): לא נכנסים")
                return
        if ((ch.get("feed") or {}).get("badge") or "live") != "live":
            self._skip(now, sym, "הגרף לא חי מ-IBKR (Yahoo / מושהה): לא נכנסים")
            return
        if self.mode == "LIVE" and (any(v == "entry" for v in self.busy.values()) or getattr(self.trade, "_busy", None)):
            a["seen"].discard((f["ts"], f["side"]))  # (another order of the radar on its way: looked at again, while fresh)
            return
        if sym in opn or sym in self.busy:
            self._skip(now, sym, f"כבר בפוזיציה / הוראה בדרך: {nm} לא נכנסת")
            return
        if S.get("quality_only"):  # (1.611: only the quality marks, SIM and LIVE alike)
            q = f.get("q") or self._q(sym, a["tf"], f["ts"], f["side"], a["preset"])
            if not q or q.get("s") is None:
                if late + QUALITY_WAIT <= FRESH:  # (scored on its own thread: looked at again, while fresh)
                    a["seen"].discard((f["ts"], f["side"]))
                else:
                    self._skip(now, sym, f"{nm}: אין ציון איכות בזמן: רק איתותים איכותיים, לא נכנסים")
                return
            if q["s"] < int(S.get("quality_min") or 60):
                self._skip(now, sym, f"{nm} באיכות {q['s']}% מתחת לסף {int(S.get('quality_min') or 60)}%: לא נכנסים")
                return
        why = self._entry_blocked(sym, now, S, opn)
        if why:
            self._skip(now, sym, why)
            return
        self._enter(sym, f, now, S, a)
        if sym in self._sim():  # (counted at once: two floors in the same look never pass max_open together)
            opn[sym] = self._sim()[sym]

    def _kill_check(self, now, S):
        """The day's loss line. Once reached it holds for the day (a bounce of the open positions never lifts it), at
        that line: when the owner moves the line, the day is judged again on the new one (1.608, the owner 21.12.2026:
        "העליתי את הסכום הפסד היומי ל-600" and still no entry: the stop had held the day at the old $100)."""
        day, K = self._day(now), self.killed
        if K is not None and K.get("day") == day and K.get("kill", S["kill"]) == S["kill"]:
            return
        pnl = self.day_pnl(now) + (self.day_pnl(now, "LIVE") if self.mode == "SIM" else 0.0)  # (real losses: always)
        if pnl <= S["kill"]:
            fresh = K is None or K.get("day") != day
            self.killed = {"day": day, "why": f"ההפסד היומי ${pnl:,.0f} הגיע לקו ${S['kill']:,.0f}", "at": now, "kill": S["kill"]}
            if fresh:
                self.disarm_all("קו ההפסד היומי")
        else:
            if K is not None and K.get("day") == day:
                log.warning("Radar semi: the day's loss line moved to $%.0f: the stop lifted (the day $%.0f)", S["kill"], pnl)
            self.killed = None

    def _entry_blocked(self, sym, now, S, opn):
        m = self._minute(now)
        if S["block_open"] and rd.OPEN_M <= m < rd.OPEN_M + OPEN_BLOCK_M:
            return "09:30-09:40: אין כניסה אוטומטית"
        if m >= self._close_m(now) - self._cut(S):
            return f"אחרי {self._hm(self._close_m(now) - self._cut(S))}: אין כניסה"
        if self.killed:
            return self.killed["why"]
        if len(opn) + len(self.busy) >= int(S["max_open"]):
            return f"כבר {int(S['max_open'])} פוזיציות פתוחות"
        if now < self.cool.get(sym, 0):
            return "בהמתנה אחרי יציאה (5 דקות)"
        return None

    # ---------- the entry ----------
    def _enter(self, sym, f, now, S, a):
        """An entry on the mark f: SIM in the shadow's book, LIVE on a thread of its own. True when it went in / its send
        started (the mark then remembered as taken: 1.598, the chaos review, never twice), False when skipped (why in
        skips)."""
        q = self._quote(sym, now)
        if q is None:
            self._skip(now, sym, "אין Bid/Ask חי")
            return False
        side = "long" if f["side"] == "floor" else "short"
        st = stop_of(f["level"], f.get("tol"), q["bid"] if side == "long" else q["ask"], side)
        if st is None:
            self._skip(now, sym, "המחיר כבר מתחת לרצפה: לא נכנסים" if side == "long" else "המחיר כבר מעל התקרה: לא נכנסים")
            return False
        stop, pct = st
        px = q["ask"] if side == "long" else q["bid"]  # (SIM: a buy at the ask, a short sale at the bid)
        qty = int(math.floor(S["entry_usd"] / px + 1e-9))
        if qty < 1:
            self._skip(now, sym, "הסכום קטן ממניה אחת")
            return False
        t0 = time.time()  # (1.597: the order's timing starts where the mark was taken; the wall clock, never self.clock)
        info = {"tf": a["tf"], "preset": a["preset"], "floor_level": f["level"], "floor_ts": f["ts"], "side": side,
                "source": a.get("source") or "armed"}
        if self.mode == "SIM":
            why = self._sim_lend_why(sym, qty) if side == "short" else None
            if why:
                self._skip(now, sym, why)
                return False
            book = self._sim()
            ref = q["bid"] if side == "long" else q["ask"]
            # (1.605: the trailing stop's fields, frozen at the entry; the twin (the other stop) followed beside it)
            book[sym] = {"qty": qty, "avg": px, "stop": stop, "entry_ts": now, "adds": 0, "spring": a["spring"], **info,
                         "tp": tp_of(side, px, S), "tp_pct": float(S["tp_pct"]) if S.get("tp_on") else None,
                         "trail": bool(S.get("trail")), "trail_pct": pct, "trail_ref": "bid" if side == "long" else "ask",
                         "mark": ref, "stop0": stop, "alt_stop": stop, "alt_mark": ref, "alt_px": None, "dragged": False}
            self._sim_save(book)
            self._ceil_watch(sym, now, self._cfg(book[sym], S))
            self._log(now, "SIM", sym, "entry", qty, px, qty, px, stop_px=stop, adds=0, **info)
            self._taken(sym, f)
            self._brain("entry", sym, info["source"], {"trade_ref": f"sim:{sym}:{int(now)}", "mode": "SIM", "side": side,
                                                       "avg": px, "qty": qty, "stop": stop, "adds": 0, "entry_ts": now}, ts=now)
            return True
        self.busy[sym] = "entry"
        self._taken(sym, f)
        th = threading.Thread(target=self._live_enter, args=(sym, f, pct, S, info, t0), daemon=True, name="radar-semi-entry")
        if self.sync:
            th.run()
        else:
            th.start()
        return True

    def _taken(self, sym, f):
        self.taken = (self.taken + [(sym, int(f["ts"]), f["side"])])[-200:]

    def _live_enter(self, sym, f, pct, S, info, t0=None):
        sent = self.clock()
        with self.lock:  # (checked again at the send: disarmed, the kill line, 15:55 meanwhile: nothing sent)
            why = ("לא מסומנת יותר" if sym not in self.armed and sym not in self.taking else
                   self.killed["why"] if self.killed else
                   "סוף היום" if self._minute(sent) >= self._close_m(sent) - self._cut(S) else None)
        if why:
            self._skip(sent, sym, f"הכניסה בוטלה לפני השליחה: {why}")
            self._alert(sym, f"הכניסה בוטלה לפני השליחה: {why}")
            self._unbusy(sym, "entry")
            with self.lock:
                self.taking.discard(sym)
            return
        try:
            # (the stop read again from IBKR's bid at the moment of sending: floor - tol, held 0.2%-3% under it)
            # (a short's stop over its ceiling, from the ask: radar_trade checks IBKR lends the stock first)
            # (1.612, the owner: "סטופ נגרר גם בסים וגם בלייב": IBKR's own trailing stop at the entry's stop %, as the
            #  SIM trail; the take-profit in the same OCA bracket)
            trail = bool(S.get("trail"))
            r = self.trade.enter(sym, info["side"], {"mode": "usd", "value": S["entry_usd"]},
                                 stop_kind="trail" if trail else "static", stop_pct=pct,
                                 tp_pct=float(S["tp_pct"]) if S.get("tp_on") else None, tf=info["tf"],
                                 preset=info["preset"], spring=S["spring"], limit_fn=limit_of, wait=FILL_WAIT,
                                 stop_px=lambda base: stop_of(f["level"], f.get("tol"), base, info["side"]),
                                 t0=t0)
            t = r.get("trade") or {}
            if (r.get("filled") or 0) > 0 and t.get("id"):
                self._adopt(sym, t["id"], S, info)
                self._log(self.clock(), "LIVE", sym, "entry", r.get("filled"), r.get("avg"), r.get("filled"), r.get("avg"),
                          stop_px=t.get("stop_px"), adds=0, note=r.get("warn"), **info)
            else:
                self._skip(self.clock(), sym, r.get("warn") or "הכניסה לא התמלאה")
                self._alert(sym, r.get("warn") or "הכניסה לא התמלאה")
        except Exception as e:
            self._skip(self.clock(), sym, f"הכניסה נדחתה: {e}"[:200])
            # (1.598, the owner: "להעלות לי טוסט שאי אפשר כי אני כבר בפוזיציה בכיוון הנגדי": every refused LIVE entry said)
            self._alert(sym, f"הכניסה נדחתה: {e}")
            log.warning("Radar semi: entry %s: %s", sym, e)
            # (no answer from IBKR, the order perhaps filled: a row of the trading mode opened since the send is ours)
            row = self.trade.open_row(sym)
            if row and (row.get("opened") or 0) >= sent - 1 and row["id"] not in self._live_ids():
                self._adopt(sym, row["id"], S, info)
        finally:
            self._unbusy(sym, "entry")
            with self.lock:
                self.taking.discard(sym)

    def _brain(self, what, *a, **k):
        """(1.605) The owner brain told (entry / act); never in a trade's way."""
        B = getattr(self.radar, "brain", None)
        if B is None:
            return
        try:
            getattr(B, what)(*a, **k)
        except Exception as e:
            log.warning("Radar semi: owner brain %s: %s", what, e)

    def _alert(self, sym, why, ok=False):
        a = {"ts": self.clock(), "sym": sym, "why": str(why)[:200]}
        if ok:
            a["ok"] = True  # (1.613: news, not a refusal: the page's toast without the ⛔)
        self.alerts = (self.alerts + [a])[-20:]

    def _adopt(self, sym, tid, S, info):
        with self.lock:
            ids = self._live_ids()
            if tid not in ids:
                self.atlas._set("radar_semi_live", (ids + [tid])[-500:])
            self.known_live[tid] = sym
            try:  # (1.605: each LIVE trade's entry source, by its id, and the owner brain told; never in a fill's way)
                src = dict(self.atlas._get("radar_semi_src") or {})
                if info.get("source") and str(tid) not in src:
                    src[str(tid)] = info["source"]
                    self.atlas._set("radar_semi_src", dict(list(src.items())[-500:]))
                    B = getattr(self.radar, "brain", None)
                    rows = self.trade._rows("WHERE id = ?", (tid,)) if B is not None else []
                    if rows:
                        self._brain("entry", sym, info["source"], B._row_pos(rows[0]))
            except Exception as e:
                log.warning("Radar semi: entry source %s: %s", sym, e)
        self._ceil_watch(sym, self.clock(), {**S, "tf": info["tf"], "preset": info["preset"]})

    # ---------- the exits ----------
    @staticmethod
    def _cfg(pos, S):
        """The trigger a position was entered on (its ceilings read on it, whatever the bar says now)."""
        tri = (pos or {}).get("triangle") or {}
        return {**S, "tf": (pos or {}).get("tf") or tri.get("tf") or S["tf"],
                "preset": (pos or {}).get("preset") or tri.get("preset") or S["preset"],
                "spring": (pos or {}).get("spring", S["spring"])}

    def _ceil_watch(self, sym, now, S):
        ch = self._marks(sym, now, S)
        self.watch[sym] = {"since": now, "seen": {(s["ts"], s["side"]) for s in (ch or {}).get("signals") or []},
                           "ok": ch is not None}

    def _ceiling(self, sym, pos, now, S):
        if not S["auto_exit"] or sym in self.busy:
            return
        w = self.watch.get(sym)
        C = self._cfg(pos, S)
        if w is None or not w.get("ok"):
            # (after a restart, or its chart not read at the entry: what is on the chart now is never a trigger)
            self._ceil_watch(sym, now, C)
            return
        if now - self.last_look.get(("x", sym), 0) < EVERY:
            return
        self.last_look[("x", sym)] = now
        if not w.get("exit"):
            ch = self._marks(sym, now, C)
            if ch is None:
                return
            period = rd.TFS[C["tf"]]
            new = [s for s in ch.get("signals") or [] if (s["ts"], s["side"]) not in w["seen"]]
            for s in new:
                w["seen"].add((s["ts"], s["side"]))
            out = "ceiling" if side_of(pos) == "long" else "floor"  # (1.593: a short closes on the next floor)
            if any(s["side"] == out and s["ts"] + period > w["since"] - rd.LOCK_GRACE for s in new):
                w["exit"] = out  # (kept till the position is gone: a refused close tried again every few seconds)
        if w.get("exit"):
            self.close(sym, reason=w["exit"], now=now)

    def _cut(self, S=None):
        """(1.612) Minutes before the close from which nothing is armed or entered: 5, or the end-of-day close's own."""
        S = S or self.settings()
        return max(DISARM_BEFORE, int(S.get("eod_min") or 0)) if S.get("eod_close") else DISARM_BEFORE

    @staticmethod
    def _hm(m):
        return f"{int(m) // 60:02d}:{int(m) % 60:02d}"

    def _eod(self, now, S):
        """(1.612, the owner: "סגירה אוטומטית של כל הפוזיציות לפני סוף היום. גם בסים וגם בלייב") Every position of Semi's
        closed: SIM at the bid / the ask, all at once; LIVE by the atomic close, on a thread of its own, tried again every
        EOD_RETRY seconds while it is still held. (1.613) With eod_manual, the trading mode's own positions (opened by
        hand) too, by its own close. (1.613, the chaos review: the trading mode sends one radar order at a time) The LIVE
        closes one after another: none sent while another radar order is on its way, and a close refused for that only
        tried again at the next look, never said as a failure. Half a minute before the close, the ones still held said
        to the owner, once."""
        tried = self.__dict__.setdefault("_eod_at", {})
        for sym in list(self._sim()):
            if sym in self.busy or now - tried.get(sym, 0) < EOD_RETRY:
                continue
            tried[sym] = now
            try:
                self.close(sym, reason="eod", now=now)
            except Exception as e:
                self._skip(now, sym, f"סגירת סוף היום: {e}"[:200])
                log.warning("Radar semi: end-of-day close %s: %s", sym, e)
        semi = [r["sym"] for r in self._live_rows()]
        manual = [x for x in self._manual_syms(now, S) if x not in semi] if S.get("eod_manual", True) else []
        self._eod_last(now, semi + manual)
        if getattr(self.trade, "_busy", None) or any(self.busy.get(x) == "close" for x in semi + manual):
            return  # (a radar order on its way: the next close once it is answered)
        for sym in semi + manual:  # (its own key: a SIM shadow's close of the stock never holds back the real one)
            if sym in self.busy or now - tried.get(("L", sym), 0) < EOD_RETRY:
                continue
            tried[("L", sym)] = now
            if sym in semi:
                try:
                    self.close(sym, reason="eod", now=now)
                except Exception as e:
                    self._skip(now, sym, f"סגירת סוף היום: {e}"[:200])
                    log.warning("Radar semi: end-of-day close %s: %s", sym, e)
            else:
                self.busy[sym] = "close"
                th = threading.Thread(target=self._manual_close, args=(sym,), daemon=True, name="radar-semi-eod")
                th.run() if self.sync else th.start()
            return  # (one at a time)

    def _eod_last(self, now, held):
        """(1.613, the chaos review) Half a minute before the close, the LIVE positions still held said once a day: a
        close refused or unanswered leaves them for the night (with their stop, maybe not their target)."""
        if not held:
            return
        d = rd.ny(now)
        left = self._close_m(now) * 60 - (d.hour * 3600 + d.minute * 60 + d.second)
        done = self.__dict__.setdefault("_eod_last_day", set())
        if left > EOD_LAST or self._day(now) in done:
            return
        done.add(self._day(now))
        self._alert(",".join(held), f"עדיין פתוחות לקראת הסגירה: {', '.join(held)}. לבדוק באינטראקטיב (סטופ ויעד)")

    @staticmethod
    def _waits(e):
        """(1.613) A close refused only because another radar order is on its way: tried again, never a failure."""
        return str(e).startswith((rt.BUSY_OTHER, rt.BUSY_SAME))

    def _manual_syms(self, now=None, S=None):
        """(1.613) The stocks of the trading mode's own open positions (not Semi's), in the account logged in (none
        before the account is read); (the chaos review) not one the owner opened by hand inside the end-of-day window:
        his own, on purpose, after the closes began."""
        acc = self.trade._account()
        if not acc:
            return []
        ours = set(self._live_ids())
        start = None
        if now is not None and S is not None:
            start = (self._close_m(now) - int(S.get("eod_min") or 5)) * 60
        out = []
        for r in self.trade._rows("WHERE status = 'open'"):  # (an entry still on its way: closed once it is open)
            if r["id"] in ours or r.get("account") not in (acc, None) or r["sym"] in out:
                continue
            if start is not None and r.get("opened"):
                o = rd.ny(float(r["opened"]))
                if self._day(float(r["opened"])) == self._day(now) and o.hour * 3600 + o.minute * 60 + o.second >= start:
                    continue
            out.append(r["sym"])
        return out

    def _manual_close(self, sym):
        """(1.613) A trading-mode position closed at the end of the day by the trading mode's own close; said to the
        owner when sent; a failure said (a skip, and to the owner once a day a stock) and tried again every EOD_RETRY
        seconds; a close that waited for another radar order tried again at the next look, unsaid."""
        try:
            r = self.trade.close(sym, t0=time.time())
            msg = "סגירת סוף היום של הפוזיציה ממצב מסחר נשלחה" + (f": {r['warn']}" if r.get("warn") else "")
            self._skip(self.clock(), sym, msg[:200])
            self._alert(sym, msg, ok=True)
            log.info("Radar semi: end-of-day close of the trading mode's %s: %s", sym, r)
        except Exception as e:
            if self._waits(e):
                self.__dict__.setdefault("_eod_at", {}).pop(("L", sym), None)
                return
            log.warning("Radar semi: end-of-day close of the trading mode's %s: %s", sym, e)
            self._skip(self.clock(), sym, f"סגירת סוף היום (מצב מסחר) נכשלה, תנוסה שוב: {e}"[:200])
            warned = self.__dict__.setdefault("_eod_warned", set())
            if (sym, self._day(self.clock())) not in warned:
                warned.add((sym, self._day(self.clock())))
                self._alert(sym, f"סגירת סוף היום של הפוזיציה ממצב מסחר נכשלה, תנוסה שוב כל 10 שניות: {e}")
        finally:
            self._unbusy(sym, "close")

    def _sim_stops(self, now, S):
        book = self._sim()
        moved = False
        for sym, p in list(book.items()):
            q = self._quote(sym, now)
            if not q or not p.get("qty"):
                continue
            sd = side_of(p)
            ref = q["bid"] if sd == "long" else q["ask"]
            if p.get("trail_pct") and quote_ok(q):
                # (1.605: the trailing stop (when the position trails) and its twin's (the other stop) move on a fresh,
                #  sane quote only; the twin's stop is the trail when the position's own is static, and the reverse)
                if p.get("trail"):
                    new, mk = trail_step(sd, p["stop"], ref, p["trail_pct"], p.get("mark"))
                    if (new, mk) != (p["stop"], p.get("mark")):
                        p["stop"], p["mark"], moved = new, mk, True
                elif p.get("alt_px") is None:
                    new, mk = trail_step(sd, p.get("alt_stop"), ref, p["trail_pct"], p.get("alt_mark"))
                    if (new, mk) != (p.get("alt_stop"), p.get("alt_mark")):
                        p["alt_stop"], p["alt_mark"], moved = new, mk, True
            alt = p.get("alt_stop")
            if p.get("trail_pct") and p.get("alt_px") is None and alt and (
                    (sd == "long" and q["bid"] <= alt) or (sd == "short" and q["ask"] >= alt)):
                p["alt_px"], p["alt_at"], moved = (min(alt, q["bid"]) if sd == "long" else max(alt, q["ask"])), now, True
            tp = p.get("tp")
            if tp and quote_ok(q) and ((sd == "long" and q["bid"] >= tp) or (sd == "short" and q["ask"] <= tp)):
                # (1.612: the take-profit, a resting limit: filled at its own price)
                if moved:
                    self._sim_save(book)
                    moved = False
                self._sim_close(sym, p, tp, "tp", now, S)
                book.pop(sym, None)
                continue
            if (sd == "long" and q["bid"] <= p["stop"]) or (sd == "short" and q["ask"] >= p["stop"]):
                if moved:
                    self._sim_save(book)
                    moved = False
                hit = min(p["stop"], q["bid"]) if sd == "long" else max(p["stop"], q["ask"])
                past = p.get("stop0") is not None and (p["stop"] > p["stop0"] if sd == "long" else p["stop"] < p["stop0"])
                self._sim_close(sym, p, hit, "trail" if p.get("trail") and past else "stop", now, S)
                book.pop(sym, None)  # (closed and saved by _sim_close: never written back)
        if moved:
            self._sim_save(book)

    @staticmethod
    def _sim_pos(sym, p):
        return {"trade_ref": f"sim:{sym}:{int(p.get('entry_ts') or 0)}", "mode": "SIM", "side": side_of(p), "avg": p.get("avg"),
                "qty": p.get("qty"), "stop": p.get("stop"), "adds": p.get("adds", 0), "entry_ts": p.get("entry_ts")}

    def _sim_close(self, sym, p, price, reason, now, S):
        if reason in ("stop", "trail"):  # (1.605: the owner brain: the shadow's stop-out, the position as it stood)
            self._brain("act", "AUTO_EXIT_STOP", sym, ts=now, exit_reason=reason, pos=self._sim_pos(sym, p))
        book = self._sim()
        book.pop(sym, None)
        self._sim_save(book)
        pnl = round(pnl_of(side_of(p), p["avg"], price, p["qty"]), 2)
        self._sim_realised(now, pnl)
        twin = {}
        if p.get("trail_pct"):  # (1.605: the twin's exit: its own stop's if hit before, else this one's, the same moment)
            apx = p.get("alt_px") if p.get("alt_px") is not None else price
            twin = {"trail": 1 if p.get("trail") else 0, "alt_kind": "static" if p.get("trail") else "trail",
                    "alt_px": apx, "alt_pnl": round(pnl_of(side_of(p), p["avg"], apx, p["qty"]), 2),
                    "dragged": 1 if p.get("dragged") else 0}
        self._log(now, "SIM", sym, "exit", p["qty"], price, 0, p["avg"], tf=p.get("tf"), preset=p.get("preset"),
                  floor_level=p.get("floor_level"), stop_px=p.get("stop"), adds=p.get("adds"), reason=reason, pnl=pnl,
                  side=side_of(p), **twin)
        self._after_exit(sym, now, S)

    def _after_exit(self, sym, now, S):
        self.watch.pop(sym, None)
        if S["single_shot"]:
            self.armed.pop(sym, None)
        else:
            self.cool[sym] = now + max(300.0, float(S["cooldown"]))

    def _live_closed(self, now, S):
        """A LIVE position of ours closed outside our close (its stop): the exit written, the stock disarmed."""
        open_ids = {r["id"]: r["sym"] for r in self._live_rows()}
        for tid, sym in list(self.known_live.items()):
            if tid in open_ids:
                continue
            rows = self.trade._rows("WHERE id = ?", (tid,))
            r = rows[0] if rows else {}
            if r and not fees_done(r) and now - float(r.get("closed") or now) < FEE_WAIT:
                continue  # (1.612: IBKR's commission report a moment after the fill: the exit written with it)
            self.known_live.pop(tid, None)
            fills = [e.get("of") for e in r.get("events") or [] if e.get("kind") == "fill" and e.get("of") in ("stop", "tp")]
            why = self.__dict__.setdefault("_exit_why", {}).pop(tid, None) or (
                ("tp" if fills[-1] == "tp" else "trail" if r.get("stop_kind") == "trail" else "stop") if fills else None)
            self._log(now, "LIVE", sym, "exit", r.get("exit_qty"), r.get("exit_avg"), 0, r.get("avg"),
                      stop_px=r.get("stop_px"), reason=(why or r.get("note") or "stop")[:60], pnl=r.get("pnl"),
                      commission=self._commission(r), side=r.get("side"))
            self._after_exit(sym, now, S)
        for tid, sym in open_ids.items():
            self.known_live.setdefault(tid, sym)

    @staticmethod
    def _commission(r):
        try:  # (1.612: IBKR's commission reports, kept on the trade as fee events)
            return round(rt.fees_of(r), 2)
        except Exception:
            return None

    # ---------- the owner's buttons (and the ceiling) ----------
    def add(self, sym, now=None, expect=None):
        """+$entry: SIM at the ask; LIVE through the trading mode, its stop resized to every share. Never after the
        day's kill line; one order at a time a stock (checked and marked under the lock)."""
        t0 = time.time()  # (1.597: the click, by the wall clock)
        sym = str(sym or "").upper()
        now = now or self.clock()
        S = self.settings()
        with self.lock:
            if sym in self.busy:
                raise ValueError("הוראה כבר בדרך במניה הזו")
            if self.killed and self.killed.get("day") == self._day(now):
                raise ValueError(f"נעצר להיום: {self.killed['why']}")
            where = self._where(sym)
            if where is None:
                raise ValueError("אין פוזיציה חצי-אוטומטית פתוחה במניה")
            if expect and expect != where:  # (the row he clicked is gone: never another one's order)
                raise ValueError("הפוזיציה השתנתה מאז שהטבלה צוירה: לרענן ולנסות שוב")
            if where == "SIM":
                book = self._sim()
                p = book.get(sym)
                q = self._quote(sym, now)
                if q is None:
                    raise ValueError("אין Bid/Ask חי")
                px = q["ask"] if side_of(p) == "long" else q["bid"]
                n = int(math.floor(S["entry_usd"] / px + 1e-9))
                if n < 1:
                    raise ValueError("הסכום קטן ממניה אחת")
                tot = p["qty"] + n
                p.update(avg=round((p["avg"] * p["qty"] + px * n) / tot, 4), qty=tot, adds=p.get("adds", 0) + 1)
                book[sym] = p
                self._sim_save(book)
                self._log(now, "SIM", sym, "add", n, px, tot, p["avg"], tf=p.get("tf"), preset=p.get("preset"),
                          floor_level=p.get("floor_level"), stop_px=p["stop"], adds=p["adds"], side=side_of(p))
                return {"ok": True, "qty": n, "total": tot, "avg": p["avg"], "stop_qty": tot}
            row = self.trade.open_row(sym)
            self.busy[sym] = "add"
        C = self._cfg(row, S)
        try:
            r = self.trade.add(sym, {"mode": "usd", "value": S["entry_usd"]}, tf=C["tf"], preset=C["preset"], spring=C["spring"],
                               limit_fn=limit_of, wait=FILL_WAIT, t0=t0)
        finally:
            self._unbusy(sym, "add")
        row = self.trade.open_row(sym) or row
        adds = len((row.get("ids") or {}).get("adds") or [])
        self._log(self.clock(), "LIVE", sym, "add", r.get("filled"), r.get("avg"), row.get("qty"), row.get("avg"),
                  tf=C["tf"], preset=C["preset"], stop_px=row.get("stop_px"), adds=adds, note=r.get("warn"), side=row.get("side"))
        return r

    def _unbusy(self, sym, what):
        with self.lock:
            if self.busy.get(sym) == what:  # (only the mark this call set: never another order's still on its way)
                self.busy.pop(sym, None)

    def close(self, sym, reason="manual", now=None, expect=None):
        """The position closed: SIM at the bid; LIVE by the 1.582 atomic close (on a thread of its own when the ceiling
        asks, so the radar's loop never waits on IBKR)."""
        t0 = time.time()  # (1.597: the click, or the exit seen, by the wall clock)
        sym = str(sym or "").upper()
        now = now or self.clock()
        S = self.settings()
        with self.lock:
            if sym in self.busy:
                raise ValueError("הוראה כבר בדרך במניה הזו")
            where = self._where(sym)
            if where is None:
                raise ValueError("אין פוזיציה חצי-אוטומטית פתוחה במניה")
            if expect and expect != where:
                raise ValueError("הפוזיציה השתנתה מאז שהטבלה צוירה: לרענן ולנסות שוב")
            if where == "SIM":
                p = self._sim().get(sym)
                q = self._quote(sym, now)
                if q is None:
                    raise ValueError("אין Bid/Ask חי")
                px = mark_px(q, side_of(p))  # (a long sold at the bid, a short bought back at the ask)
                if reason in ("ceiling", "floor"):  # (1.605: the owner brain: the ceiling's exit, the position as it stood)
                    self._brain("act", "AUTO_EXIT_CEILING", sym, ts=now, exit_reason=reason, pos=self._sim_pos(sym, p))
                self._sim_close(sym, p, px, reason, now, S)
                return {"ok": True, "qty": p["qty"], "price": px}
            self.busy[sym] = "close"
        if reason in ("ceiling", "floor", "eod"):  # (the robot's own exits: never the loop waiting on IBKR)
            th = threading.Thread(target=self._live_close, args=(sym, reason, S, t0), daemon=True, name="radar-semi-close")
            th.run() if self.sync else th.start()
            return {"ok": True, "sent": True}
        return self._live_close(sym, reason, S, t0)

    def move(self, sym, leg, price, expect=None, now=None):
        """(1.595, the owner: the lines on the grid's chart, moved by hand) A position's stop (or a LIVE take-profit) dragged
        on the radar's chart. SIM: the shadow's stop, on the right side of the price it closes at. LIVE: IBKR's own order
        moved by the trading mode (radar_trade.move: its checks, the stop re-sent to IBKR). {"ok", "price", ...}."""
        sym = str(sym or "").upper()
        now = now or self.clock()
        price = round(float(price), 2)
        if leg not in ("stop", "tp"):
            raise ValueError("קו לא מוכר")
        if not price > 0:
            raise ValueError("מחיר לא תקין")
        with self.lock:
            if sym in self.busy:
                raise ValueError("הוראה כבר בדרך במניה הזו")
            p = self._sim().get(sym)
            where = "SIM" if p is not None else ("LIVE" if self.trade.open_row(sym) else None)
            if where is None:
                raise ValueError("אין פוזיציה פתוחה במניה")
            if expect and expect != where:
                raise ValueError("הפוזיציה השתנתה מאז שהגרף צויר: לרענן ולנסות שוב")
            if where == "SIM":
                if leg != "stop":
                    raise ValueError("לפוזיציית SIM אין טייק פרופיט")
                q = self._quote(sym, now)
                if q is None:
                    raise ValueError("אין Bid/Ask חי")
                sd = side_of(p)
                px = mark_px(q, sd)
                name = "ה-Bid" if sd == "long" else "ה-Ask"
                if (sd == "long" and price >= px) or (sd == "short" and price <= px):
                    raise ValueError(f"הסטופ בצד הלא נכון של המחיר ({name} {px:.2f}): לא הוזז")
                pct = abs(px - price) / px * 100
                if p.get("trail") and (pct < STOP_MIN_PCT or abs(px - price) <= (q["ask"] - q["bid"])):
                    # (1.605, the team: never clamped: under 0.2% or inside the spread, refused, the bid / ask named)
                    raise ValueError(f"סטופ נגרר במרחק {pct:.2f}% מ{name} {px:.2f}: קרוב מדי (מינימום "
                                     f"{STOP_MIN_PCT:.2f}% ומעבר למרווח {q['bid']:.2f}/{q['ask']:.2f}): לא הוזז")
                book = self._sim()
                old = book[sym]["stop"]
                book[sym]["stop"] = price
                book[sym]["dragged"] = True
                if book[sym].get("trail"):
                    # (the dragged price is the stop, its distance from the bid / ask the new %, the best price seen from
                    #  now; a drag may loosen it)
                    book[sym].update(trail_pct=round(pct, 3), mark=px)
                self._sim_save(book)
                self._log(now, "SIM", sym, "stop_move", p["qty"], price, p["qty"], p["avg"], stop_px=price,
                          tf=p.get("tf"), preset=p.get("preset"), side=sd, note=f"הוזז ידנית מ-{old}")
                return {"ok": True, "price": price, "mode": "SIM"}
        r = self.trade.move(sym, leg, price)  # (LIVE: outside the lock, IBKR answers in seconds)
        row = self.trade.open_row(sym)
        if row is not None and row["id"] in set(self._live_ids()):
            self._log(self.clock(), "LIVE", sym, "stop_move" if leg == "stop" else "tp_move", row["qty"], r.get("price"),
                      row["qty"], row["avg"], stop_px=r.get("price") if leg == "stop" else row.get("stop_px"),
                      side=row.get("side"), note="הוזז ידנית בגרף")
        return dict(r, mode="LIVE")

    def _live_close(self, sym, reason, S, t0=None):
        row = self.trade.open_row(sym)
        C = self._cfg(row, S)
        job = None
        if row and reason in ("ceiling", "floor"):  # (1.605: the owner brain: the ceiling's exit as it stood, written once sent)
            B = getattr(self.radar, "brain", None)
            try:
                job = B.snap("AUTO_EXIT_CEILING", sym, pos=B._row_pos(row), exit_reason=reason) if B is not None else None
            except Exception as e:
                log.warning("Radar semi: owner brain: %s", e)
        try:
            r = self.trade.close(sym, tf=C["tf"], preset=C["preset"], spring=C["spring"], t0=t0)
        except Exception as e:
            self._brain("drop", job)
            if reason == "eod" and self._waits(e):  # (1.613: another radar order on its way: the next look, unsaid)
                self.__dict__.setdefault("_eod_at", {}).pop(("L", sym), None)
                return None
            log.warning("Radar semi: close %s (%s): %s", sym, reason, e)
            if reason not in ("ceiling", "floor", "eod"):
                raise
            what = {"ceiling": "בתקרה", "floor": "ברצפה", "eod": "של סוף היום"}[reason]
            self._skip(self.clock(), sym, f"היציאה {what} נכשלה, תנוסה שוב: {e}"[:200])
            warned = self.__dict__.setdefault("_eod_warned", set())
            if reason == "eod" and (sym, self._day(self.clock())) not in warned:  # (1.612, the review: said to the owner
                warned.add((sym, self._day(self.clock())))  # too, once a day a stock; tried again every 10 s)
                self._alert(sym, f"סגירת סוף היום נכשלה, תנוסה שוב כל 10 שניות: {e}")
            return None
        finally:
            self._unbusy(sym, "close")
        self._brain("commit", job)
        with self.lock:
            tid = next((t for t, s in self.known_live.items() if s == sym), None)
            rows = self.trade._rows("WHERE id = ?", (tid,)) if tid else []
            row = rows[0] if rows else {}
            if row and row.get("status") not in ("sending", "open") and not fees_done(row):
                self.__dict__.setdefault("_exit_why", {})[tid] = reason  # (1.612: written by _live_closed with its fees)
            elif row and row.get("status") not in ("sending", "open"):
                self.known_live.pop(tid, None)
                self._log(self.clock(), "LIVE", sym, "exit", row.get("exit_qty"), row.get("exit_avg"), 0, row.get("avg"),
                          tf=C["tf"], preset=C["preset"], stop_px=row.get("stop_px"),
                          adds=len((row.get("ids") or {}).get("adds") or []), reason=reason, pnl=row.get("pnl"),
                          commission=self._commission(row), note=r.get("warn"), side=row.get("side"))
                self._after_exit(sym, self.clock(), S)
        return r

    # ---------- the ledger ----------
    def _log(self, now, mode, sym, event, qty, price, total, avg, tf=None, preset=None, floor_level=None, stop_px=None,
             adds=None, reason=None, commission=None, pnl=None, note=None, floor_ts=None, side=None, source=None,
             trail=None, alt_kind=None, alt_px=None, alt_pnl=None, dragged=None):
        if not self.csv_path:
            return
        row = {"ts": round(now, 3), "time_ny": rd.ny(now).strftime("%Y-%m-%d %H:%M:%S"), "mode": mode, "sym": sym,
               "event": event, "qty": qty, "price": price, "total_qty": total, "avg": avg, "trigger_tf": tf,
               "preset": preset, "floor_level": floor_level, "stop_px": stop_px, "adds_count": adds,
               "exit_reason": reason, "commission": commission, "pnl": pnl, "note": note, "side": side, "source": source,
               "trail": trail, "alt_kind": alt_kind, "alt_px": alt_px, "alt_pnl": alt_pnl, "dragged": dragged}
        try:
            with self.lock:
                self._write(row)
        except Exception as e:
            log.warning("Radar semi: ledger: %s", e)

    def _write(self, row):
        new = not os.path.exists(self.csv_path)
        if not new:  # (1.593: a file of an older header gets the new columns, its rows kept)
            with open(self.csv_path, encoding="utf-8") as fh:
                head = fh.readline().strip().split(",")
            if head != list(CSV_COLS):
                with open(self.csv_path, encoding="utf-8") as fh:
                    old = list(csv.DictReader(fh))
                tmp = self.csv_path + ".tmp"  # (the chaos review: a deploy mid-rewrite never leaves half a ledger)
                with open(tmp, "w", newline="", encoding="utf-8") as fh:
                    w = csv.DictWriter(fh, fieldnames=CSV_COLS, extrasaction="ignore")
                    w.writeheader()
                    for r in old:
                        w.writerow({k: r.get(k, "") or ("long" if k == "side" else "") for k in CSV_COLS})
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.csv_path)
        with open(self.csv_path, "a", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=CSV_COLS)
            if new:
                w.writeheader()
            w.writerow({k: ("" if v is None else v) for k, v in row.items()})

    def ledger(self, n=50, net=False):
        if not self.csv_path or not os.path.exists(self.csv_path):
            return []
        with open(self.csv_path, encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))[-n:]
        return self._net_ledger(rows) if net else rows  # (1.613: the page's: its LIVE exits net, from their trades)

    def exits(self, n=8):
        """(1.596, the owner: "שאני מסיים עסקה להעלות טוסט עם כפתור סגירה של סיכום העסקה עם רווח והפסד. וכמה זמן העסקה
        היתה. וכמה רווח או הפסד באחוזים") The last exits from the ledger, newest first: {ts, sym, mode, side, qty, avg,
        price, pnl, pct (of the money put in), secs (from its entry), reason}. Read again only when the file changed."""
        if not self.csv_path or not os.path.exists(self.csv_path):
            return []
        st = os.stat(self.csv_path)
        key = (st.st_mtime_ns, st.st_size)
        if getattr(self, "_exits_key", None) == key:
            return self._net_exits(self._exits)  # (1.613: the trade's pnl read again: a commission read late)
        opened, out = {}, []
        with open(self.csv_path, encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                k = (r.get("mode"), r.get("sym"))
                try:
                    ts = float(r.get("ts") or 0)
                except ValueError:
                    continue
                if r.get("event") == "entry":
                    opened[k] = ts
                elif r.get("event") == "exit":
                    num = lambda f: float(r[f]) if r.get(f) not in (None, "") else None
                    qty, avg, pnl = num("qty"), num("avg"), num("pnl")
                    t0 = opened.pop(k, None)
                    out.append({"ts": ts, "sym": r.get("sym"), "mode": r.get("mode"), "side": r.get("side") or "long",
                                "qty": qty, "avg": avg, "price": num("price"), "pnl": pnl,
                                "pct": round(pnl / (avg * qty) * 100, 2) if pnl is not None and avg and qty else None,
                                "secs": round(ts - t0) if t0 else None, "reason": r.get("exit_reason") or ""})
        self._exits_key, self._exits = key, out[-n:][::-1]
        return self._net_exits(self._exits)

    def _trade_of(self, items):
        """(1.613) For the LIVE exits of the ledger (dicts with "mode", "sym", "ts"): a function giving an exit its radar
        trade, the stock's, closed nearest the exit (within EXIT_MATCH seconds), or None."""
        ts = []
        for x in items:
            try:
                if x.get("mode") == "LIVE" and x.get("event", "exit") == "exit":
                    ts.append(float(x.get("ts") or 0))
            except (TypeError, ValueError):
                pass
        rows = []
        if ts:
            try:
                ids = self._live_ids()  # (1.613, the chaos review: Semi's own trades only, never a manual one)
                if ids:
                    rows = self.trade._rows(f"WHERE id IN ({','.join('?' * len(ids))}) AND closed >= ? AND closed <= ? "
                                            "AND pnl IS NOT NULL", tuple(ids) + (min(ts) - EXIT_MATCH, max(ts) + EXIT_MATCH))
            except Exception as e:
                log.warning("Radar semi: the exits' trades: %s", e)

        def of(x):
            try:
                t = float(x.get("ts") or 0)
            except (TypeError, ValueError):
                return None
            near = [r for r in rows if r.get("sym") == x.get("sym") and r.get("closed")
                    and abs(float(r["closed"]) - t) <= EXIT_MATCH]
            return min(near, key=lambda r: abs(float(r["closed"]) - t)) if near else None
        return of

    def _net_exits(self, out):
        """(1.613, the owner: "לא תשאיר ככה", to "the exit cards shown before 1.612 keep the old amount") A LIVE exit's
        pnl and pct as its radar trade has them now: net of IBKR's commissions, the ones read late too (the ledger's row
        is written once)."""
        if not any(x.get("mode") == "LIVE" for x in out):
            return out  # (the cached list itself: nothing of a trade's to read again)
        of = self._trade_of(out)
        res = []
        for x in out:
            r = of(x) if x.get("mode") == "LIVE" else None
            if r is not None:
                pnl = round(float(r["pnl"]), 2)
                avg, qty = x.get("avg"), x.get("qty")
                x = dict(x, pnl=pnl, pct=round(pnl / (avg * qty) * 100, 2) if avg and qty else x.get("pct"),
                         fees=self._commission(r))
            res.append(x)
        return res

    def _net_ledger(self, rows):
        """(1.613) The ledger's LIVE exits with their trade's pnl and commission as they are now (net of IBKR's fees);
        the file itself as it was written."""
        of = self._trade_of(rows)
        res = []
        for x in rows:
            r = of(x) if x.get("mode") == "LIVE" and x.get("event") == "exit" else None
            if r is not None:
                c = self._commission(r)
                x = dict(x, pnl=f"{float(r['pnl']):.2f}", commission="" if c is None else f"{c:.2f}")
            res.append(x)
        return res

    def sim_history(self, limit=200):
        """(1.611, the owner: "תחזיר את היכולת שלי לראות את הסיכום של מה היה בSim היום ... בטבלה של הטריידים") The SIM
        trades from the ledger, as RadarTrade.history() has a real one: {"id", "sym", "side", "mode": "sim", "status",
        "qty", "entry" (the first fill), "avg" (with the adds), "exit", "pnl", "pnl_pct" (of the money put in), "opened",
        "closed", "adds", "mark"}, newest first; the open ones from the SIM book. Read again only when the file changed."""
        out = []
        if self.csv_path and os.path.exists(self.csv_path):
            st = os.stat(self.csv_path)
            key = (st.st_mtime_ns, st.st_size)
            if getattr(self, "_simh_key", None) != key:
                num = lambda r, f: float(r[f]) if r.get(f) not in (None, "") else None
                opn, done = {}, []
                with open(self.csv_path, encoding="utf-8") as fh:
                    for r in csv.DictReader(fh):
                        if r.get("mode") != "SIM":
                            continue
                        try:
                            ts = float(r.get("ts") or 0)
                        except ValueError:
                            continue
                        sym, ev = r.get("sym"), r.get("event")
                        if ev == "entry":
                            opn[sym] = {"sym": sym, "side": r.get("side") or "long", "entry": num(r, "price"),
                                        "avg": num(r, "avg") or num(r, "price"), "qty": num(r, "total_qty") or num(r, "qty"),
                                        "opened": ts, "adds": 0, "level": num(r, "floor_level")}
                        elif ev == "add" and sym in opn:
                            t = opn[sym]
                            t["adds"] += 1
                            t["avg"] = num(r, "avg") or t["avg"]
                            t["qty"] = num(r, "total_qty") or t["qty"]
                        elif ev == "exit":
                            t = opn.pop(sym, None) or {"sym": sym, "side": r.get("side") or "long", "entry": num(r, "avg"),
                                                        "opened": ts, "adds": 0, "level": None}
                            qty, avg, pnl = num(r, "qty"), num(r, "avg"), num(r, "pnl")
                            t.update({"qty": qty or t.get("qty"), "avg": avg or t.get("avg"), "exit": num(r, "price"),
                                      "pnl": pnl, "closed": ts, "status": "closed", "reason": r.get("exit_reason") or "",
                                      "pnl_pct": round(pnl / (avg * qty) * 100, 2) if pnl is not None and avg and qty else None})
                            done.append(t)
                self._simh_key, self._simh = key, done
            out = list(self._simh)
        for sym, p in (self._sim() or {}).items():
            if p.get("qty"):
                out.append({"sym": sym, "side": side_of(p), "entry": p.get("avg"), "avg": p.get("avg"), "qty": p.get("qty"),
                            "opened": p.get("entry_ts"), "adds": p.get("adds", 0), "status": "open", "pnl": None,
                            "pnl_pct": None, "level": p.get("floor_level")})
        out.sort(key=lambda t: t.get("opened") or 0, reverse=True)
        rows = []
        for t in out[:limit]:
            lvl = t.pop("level", None)
            rows.append(dict(t, id=f"sim:{t['sym']}:{int(t.get('opened') or 0)}", mode="sim",
                             mark={"side": "ceiling" if t.get("side") == "short" else "floor", "level": lvl} if lvl else None))
        return rows

    # ---------- the page ----------
    def _q(self, sym, tf, ts, side, preset=None, pos_side=None):
        """(1.610) The signal quality of the mark a position was entered on (display only); None when unknown, or when
        the mark is not of the position's side (a LIVE row's mark is the one near the price at its send: the review)."""
        if ts is None or side not in ("floor", "ceiling") or tf not in ("1m", "5m"):
            return None
        if pos_side and side != ("ceiling" if pos_side == "short" else "floor"):
            return None
        try:
            return self.radar.quality_of(sym, tf, ts, side, preset)
        except Exception:
            return None

    def view(self, now=None):
        now = now or self.clock()
        S = self.settings()
        rows = []
        if True:
            for sym, p in self._sim().items():
                q, sd = self.trade._quote(sym), side_of(p)
                px = mark_px(q, sd); bid = px  # (the price it closes at: the bid under a long, the ask over a short)
                rows.append({"sym": sym, "mode": "SIM", "semi": True, "side": sd, "shares": p["qty"], "avg": p["avg"], "bid": bid,
                             "pnl": None if not px else round(pnl_of(sd, p["avg"], px, p["qty"]), 2),
                             "pnl_pct": None if not px else round(pnl_of(sd, p["avg"], px, 1) / p["avg"] * 100, 2), "stop": p["stop"],
                             "stop_qty": p["qty"], "adds": p.get("adds", 0), "busy": self.busy.get(sym),
                             # (1.605: a trailing SIM stop, its % and the price it follows)
                             "stop_kind": "trail" if p.get("trail") else "static", "tp": p.get("tp"),
                             "trail_pct": p.get("trail_pct") if p.get("trail") else None,
                             # (1.610: the signal quality of the mark it was entered on)
                             "q": self._q(sym, p.get("tf"), p.get("floor_ts"), "ceiling" if sd == "short" else "floor",
                                          p.get("preset"), sd)})
        semi = set(self._live_ids())
        for r in self.trade._rows("WHERE status IN ('sending', 'open')"):
            q, sd = self.trade._quote(r["sym"]), side_of(r)
            px = mark_px(q, side_of(r)); bid = px
            rows.append({"sym": r["sym"], "mode": "LIVE", "semi": r["id"] in semi, "side": r["side"], "shares": r["qty"],
                         "avg": r["avg"], "bid": bid,
                         "pnl": None if not (px and r["avg"]) else round(pnl_of(sd, r["avg"], px, r["qty"]) - rt.fees_of(r), 2),
                         "pnl_pct": None if not (px and r["avg"] and r["qty"]) else round((pnl_of(sd, r["avg"], px, r["qty"]) - rt.fees_of(r)) / (r["avg"] * r["qty"]) * 100, 2),
                         "stop": r.get("stop_px"), "stop_kind": r.get("stop_kind"), "tp": r.get("tp_px"),
                         "adds": len((r.get("ids") or {}).get("adds") or []),
                         "busy": self.busy.get(r["sym"]),
                         "q": self._q(r["sym"], (r.get("triangle") or {}).get("tf"),
                                      ((r.get("triangle") or {}).get("entry") or {}).get("ts"),
                                      ((r.get("triangle") or {}).get("entry") or {}).get("side"),
                                      (r.get("triangle") or {}).get("preset"), sd)})
        return {"now": now, "mode": self.mode, "settings": S,
                "armed": {s: {"ts": a["ts"], "tf": a["tf"], "preset": a["preset"]} for s, a in self.armed.items()},
                "positions": rows, "day_pnl": round(self.day_pnl(now), 2), "killed": self.killed,
                # (1.602, the owner: "עשיתי איזה 150 דולר רווח היום" and the bar said -$10.12: after a restart the mode is
                # SIM and day_pnl followed it; the bar shows both days, the real money's first)
                "day_live": round(self.day_pnl(now, "LIVE"), 2), "day_sim": round(self.day_pnl(now, "SIM"), 2),
                "skips": [{"ts": t, "sym": s, "why": w} for t, s, w in self.skips[-10:]][::-1], "exits": self.exits(),
                "alerts": self.alerts[-10:], "taken": [list(x) for x in self.taken[-40:]], "session": rd.session_state(now, False)}
