"""Signal quality v1 (the owner & advisor's "Ship Now Spec", 21.12.2026): a score 0-100 and a confluence count 0-6 on
every locked 1m / 5m floor or ceiling of the radar, shown on the page and logged with its outcome for the calibration
of 28.12. DISPLAY AND LOGGING ONLY: nothing here enters, exits or skips a trade.

Strictly causal: a mark on bar i is scored from bars[:i+1] (its own bar closed when it locked), the marks locked before
it, and QQQ's 1-minute bars closed by its bar's close. score(bars[:i+1]) == score(bars + any later bars): the tests
check it.

The six pillars (the ceiling the exact mirror of the floor):
1. Candle & signal (0-20): Spring +12 / Tweezer +5; a strong close with a rejection wick +5; the close within 0.35 ATR of
   the level +3.
2. Prior structure & levels, in the background, never drawn (0-20): a higher low than today's prior floor, or a clean
   double-bottom test of it, +10; the level within max(tol, 0.15 ATR) of an earlier mark today, the VWAP, the 15-minute
   opening range's high / low, yesterday's high / low / close or a whole dollar +10.
3. Tape & relative strength (0-20): QQQ not making a new 5-minute low (a ceiling: high) +10; the stock's 15-minute
   return above QQQ's (a ceiling: below) +10. No QQQ bars: 0, said so.
4. Volume (0-15): the bar's volume vs the 20 bars before >= 1.5x +8 (>= 1.2x +4); the day's volume so far vs the same
   time on the sessions before (RVOL) >= 1.5x +7 (>= 1.1x +3).
5. Trend (0-15): the close above the session VWAP (a ceiling: below) +8; the 5-minute EMA20 rising (falling) +7.
6. Time of day, the bar's close New York time (0-10): 9:40-11:15 or 14:30-15:45 +10; 11:30-13:30 +2; other regular
   hours +5.
Confluence: the pillars scoring at least 60% of their most. Tier: T4 >= 75 with 4+ pillars, T3 >= 60, T2 >= 40, else T1.

Everything is in QUALITY_V1: the weights, the thresholds, the windows, the tiers.
"""
import bisect
import json
import logging
import queue
import random
import threading
import time

from . import discovery as dv

log = logging.getLogger("polybot")

QUALITY_V1 = {
    "version": "v1",
    "w": {"spring": 12, "tweezer": 5, "close_wick": 5, "chase": 3,
          "structure": 10, "near_level": 10,
          "qqq_tape": 10, "rs": 10,
          "vol_hi": 8, "vol_lo": 4, "rvol_hi": 7, "rvol_lo": 3,
          "vwap": 8, "ema_slope": 7,
          "tod_prime": 10, "tod_lunch": 2, "tod_other": 5},
    "th": {"close_pos": 0.6, "wick": 0.25, "chase_atr": 0.35, "near_atr": 0.15, "vol_hi": 1.5, "vol_lo": 1.2,
           "rvol_hi": 1.5, "rvol_lo": 1.1, "rvol_days": 10, "vol_n": 20, "atr_n": 14, "ema_n": 20, "or_min": 15,
           "conf_frac": 0.6},
    # (New York minutes of the bar's close, half-open [start, end))
    "tod": {"prime": [[580, 675], [870, 945]], "lunch": [[690, 810]]},
    "tiers": [[75, "T4"], [60, "T3"], [40, "T2"]], "t4_conf": 4,
    "outcome": {"adr_frac": 0.25, "minutes": 60, "adr_days": 5, "adr_min_days": 3},
}

PILLARS = ("candle", "levels", "tape", "volume", "trend", "time")


def pillar_max(cfg=QUALITY_V1):
    w = cfg["w"]
    return {"candle": max(w["spring"], w["tweezer"]) + w["close_wick"] + w["chase"],
            "levels": w["structure"] + w["near_level"], "tape": w["qqq_tape"] + w["rs"],
            "volume": max(w["vol_hi"], w["vol_lo"]) + max(w["rvol_hi"], w["rvol_lo"]),
            "trend": w["vwap"] + w["ema_slope"], "time": max(w["tod_prime"], w["tod_lunch"], w["tod_other"])}


def tier_of(score, conf, cfg=QUALITY_V1):
    for lo, name in cfg["tiers"]:
        if score >= lo and (name != "T4" or conf >= cfg["t4_conf"]):
            return name
    return "T1"


def _in(m, spans):
    return any(a <= m < b for a, b in spans)


class Scorer:
    """One chart's bars (closed, oldest first: (ts, o, h, l, c, v), ts the bar's start), its timeframe ("1m" / "5m")
    and QQQ's 1-minute bars: what every mark's score needs, worked out once."""

    def __init__(self, bars, tf, qqq=None, cfg=QUALITY_V1):
        self.cfg, self.tf = cfg, tf
        self.k = 5 if tf == "5m" else 1
        self.period = 60 * self.k
        self.bars = [tuple(b[:6]) for b in bars]
        self.ts = [b[0] for b in self.bars]
        self.qqq = list(qqq or [])
        self.qts = [b[0] for b in self.qqq]
        n = len(self.bars)
        # (each bar's session, and the session's running sums: the VWAP and the day's volume so far)
        self.day = [dv.day_of(t) for t in self.ts]
        self.d0 = [0] * n
        self.cpv, self.cv = [0.0] * n, [0.0] * n
        for i, b in enumerate(self.bars):
            new = i == 0 or self.day[i] != self.day[i - 1]
            self.d0[i] = i if new else self.d0[i - 1]
            pv = (b[2] + b[3] + b[4]) / 3.0 * (b[5] or 0)
            self.cpv[i] = pv + (0.0 if new else self.cpv[i - 1])
            self.cv[i] = (b[5] or 0) + (0.0 if new else self.cv[i - 1])
        # (each session: its bars' start minutes and running volume (RVOL), its regular-hours high / low / close)
        self.days, self.dmin, self.dvol, self.dhlc = [], {}, {}, {}
        for i, b in enumerate(self.bars):
            d = self.day[i]
            if d not in self.dmin:
                self.days.append(d)
                self.dmin[d], self.dvol[d] = [], []
            self.dmin[d].append(dv.minute_et(b[0]))
            self.dvol[d].append(self.cv[i])
            if dv.rth_minute(b[0]):
                h = self.dhlc.get(d)
                self.dhlc[d] = (b[2], b[3], b[4]) if h is None else (max(h[0], b[2]), min(h[1], b[3]), b[4])
        # (the 5-minute closes for the EMA20: the chart's own bars on 5m, the 1-minute bars made into 5 on 1m)
        self.b5 = self.bars if self.k == 5 else dv.agg(self.bars, 5)
        self.b5end = [b[0] + 300 for b in self.b5]

    # ---------- the pieces ----------
    def _atr(self, i):
        n = self.cfg["th"]["atr_n"]
        return dv.atr(self.bars[max(0, i - n * 12):i], n)  # (the bars before the mark's: its own range never in it)

    def vwap(self, i):
        return self.cpv[i] / self.cv[i] if self.cv[i] > 0 else self.bars[i][4]

    def _rvol(self, i):
        d, m = self.day[i], dv.minute_et(self.bars[i][0])
        now = self.cv[i]
        j = self.days.index(d)
        past = []
        for pd in self.days[max(0, j - self.cfg["th"]["rvol_days"]):j]:
            k = bisect.bisect_right(self.dmin[pd], m)
            if k:
                past.append(self.dvol[pd][k - 1])
        avg = sum(past) / len(past) if past else 0
        return now / avg if avg > 0 else None

    def _ema_slope(self, close_ts):
        j = bisect.bisect_right(self.b5end, close_ts)
        n = self.cfg["th"]["ema_n"]
        prev, e = dv.ema_pair([b[4] for b in self.b5[max(0, j - 200):j]], n)
        return None if prev is None or e is None else e - prev

    def _prev_day(self, i):
        j = self.days.index(self.day[i])
        for pd in reversed(self.days[:j]):
            if pd in self.dhlc:
                return self.dhlc[pd]
        return None

    def _or(self, i, close_ts):
        """The 15-minute opening range of the mark's session, once it is over by close_ts: (high, low) or None."""
        om = self.cfg["th"]["or_min"]
        if dv.minute_et(close_ts - 60) + 1 < dv.OPEN_M + om:
            return None
        xs = [b for b in self.bars[self.d0[i]:i + 1] if dv.OPEN_M <= dv.minute_et(b[0]) < dv.OPEN_M + om]
        return (max(b[2] for b in xs), min(b[3] for b in xs)) if xs else None

    def adr(self, i):
        """The average regular-hours range of the sessions before the mark's (up to adr_days, at least adr_min_days)."""
        o = self.cfg["outcome"]
        j = self.days.index(self.day[i])
        rs = [self.dhlc[d][0] - self.dhlc[d][1] for d in self.days[max(0, j - o["adr_days"]):j] if d in self.dhlc]
        return sum(rs) / len(rs) if len(rs) >= o["adr_min_days"] else None

    def _ret(self, i, minutes):
        n = minutes // self.k
        if i < n or not self.bars[i - n][4]:
            return None
        return (self.bars[i][4] / self.bars[i - n][4] - 1) * 100

    def _qqq(self, close_ts):
        """QQQ's state a minute before the mark's close, from its bars closed by then (the chaos review: QQQ's last
        minute often not in yet at the lock, so the minute before, always: the same score live and recomputed); None
        when its last is older still."""
        if not self.qqq:
            return None
        k = bisect.bisect_right(self.qts, close_ts - 120)
        if not k or self.qts[k - 1] < close_ts - 180:
            return None
        return dv.ctx_of(self.qqq[:k], close_ts - 60)

    # ---------- one mark ----------
    def score(self, s, prior=()):
        """The score of the mark s (detect()'s: "ts", "side", "kind", "level", "tol") from the bars up to its own and
        the marks locked before it (prior: marks with "ts", "side", "level"). None for a mark not on these bars.
        {"v", "score", "conf", "tier", "p": [the six pillars' points], "why": [[code, ok, value, points], ...] (the page
        words them), "raw": the values behind them (the log's), "adr"}."""
        i = bisect.bisect_left(self.ts, s["ts"])
        if i >= len(self.ts) or self.ts[i] != s["ts"]:
            return None
        cfg, w, th = self.cfg, self.cfg["w"], self.cfg["th"]
        floor = s["side"] == "floor"
        sg = 1 if floor else -1
        o, h, l, c, v = self.bars[i][1:6]
        lvl, tol = float(s.get("level") or (l if floor else h)), float(s.get("tol") or 0)
        close_ts = self.ts[i] + self.period
        a = self._atr(i)
        band = max(tol, th["near_atr"] * a) if a else tol
        pts = {p: 0 for p in PILLARS}
        why, raw = [], {"close": c, "level": lvl, "atr": a, "band": band}

        def add(p, code, ok, val="", n=0):
            pts[p] += n
            why.append([code, bool(ok), val, n])

        # 1. the candle and the signal
        spring = s.get("kind") == "spring"
        add("candle", "spring" if spring else "tweezer", True, "", w["spring"] if spring else w["tweezer"])
        rng = h - l
        cpos = ((c - l) / rng if floor else (h - c) / rng) if rng > 0 else None
        wick = ((min(o, c) - l) / rng if floor else (h - max(o, c)) / rng) if rng > 0 else None
        raw.update(kind=s.get("kind"), close_pos=cpos, wick=wick)
        good = cpos is not None and cpos >= th["close_pos"] and wick >= th["wick"]
        add("candle", "cw", good, "", w["close_wick"] if good else 0)
        chase = (c - lvl) / a * sg if a else None
        raw["chase_atr"] = chase
        ok = chase is not None and chase <= th["chase_atr"]
        add("candle", "chase", ok, f"{chase:.2f}" if chase is not None else "", w["chase"] if ok else 0)
        # 2. the structure and the levels before it (today's)
        today = [m for m in prior if m["ts"] < s["ts"] and dv.day_of(m["ts"]) == self.day[i] and m.get("level")]
        same = [m for m in today if m["side"] == s["side"]]
        st = None
        if same:
            d = (lvl - float(same[-1]["level"])) * sg
            st = "double" if abs(d) <= band else "higher" if d > 0 else None
        raw["structure"] = st
        add("levels", "struct", bool(st), f"{st}:{float(same[-1]['level']):.2f}" if st else "",
            w["structure"] if st else 0)
        cands = [("pf" if m["side"] == "floor" else "pc", float(m["level"])) for m in today]
        cands.append(("vwap", self.vwap(i)))
        orr = self._or(i, close_ts)
        if orr:
            cands += [("orh", orr[0]), ("orl", orr[1])]
        pdy = self._prev_day(i)
        if pdy:
            cands += [("pdh", pdy[0]), ("pdl", pdy[1]), ("pdc", pdy[2])]
        cands.append(("round", float(round(lvl))))
        near = min(((abs(lvl - x), name, x) for name, x in cands if x), default=None)
        ok = bool(near) and near[0] <= band
        raw["near"] = near[1] if ok else None
        add("levels", "near", ok, f"{near[1]}:{near[2]:.2f}" if ok else "", w["near_level"] if ok else 0)
        # 3. the tape: QQQ, and the stock against it
        qc = self._qqq(close_ts)
        if not qc:
            raw.update(qqq_extreme=None, rs=None)
            add("tape", "noqqq", False)
        else:
            ext = bool(qc.get("making_5m_low") if floor else qc.get("making_5m_high"))
            raw["qqq_extreme"] = ext
            add("tape", "qqq", not ext, "", 0 if ext else w["qqq_tape"])
            mine = self._ret(i, 15)
            rs = None if mine is None or qc.get("ret_15m") is None else mine - qc["ret_15m"]
            raw["rs"] = rs
            ok = rs is not None and rs * sg > 0
            add("tape", "rs", ok, f"{rs:.2f}" if rs is not None else "", w["rs"] if ok else 0)
        # 4. the volume
        n = th["vol_n"]
        vols = [b[5] or 0 for b in self.bars[max(0, i - n):i]]
        vr = (v or 0) / (sum(vols) / n) if len(vols) == n and sum(vols) > 0 else None
        raw["vol_ratio"] = vr
        p = w["vol_hi"] if vr is not None and vr >= th["vol_hi"] else w["vol_lo"] if vr is not None and vr >= th["vol_lo"] else 0
        add("volume", "vol", p > 0, f"{vr:.1f}" if vr is not None else "", p)
        rv = self._rvol(i)
        raw["rvol"] = rv
        p = w["rvol_hi"] if rv is not None and rv >= th["rvol_hi"] else w["rvol_lo"] if rv is not None and rv >= th["rvol_lo"] else 0
        add("volume", "rvol", p > 0, f"{rv:.1f}" if rv is not None else "", p)
        # 5. the trend
        vw = self.vwap(i)
        ok = (c - vw) * sg > 0
        raw["vwap"] = vw
        add("trend", "vwap", ok, "above" if c > vw else "below" if c < vw else "at", w["vwap"] if ok else 0)
        sl = self._ema_slope(close_ts)
        raw["ema_slope"] = sl
        ok = sl is not None and sl * sg > 0
        add("trend", "ema", ok, "" if sl is None else "up" if sl > 0 else "down" if sl < 0 else "flat",
            w["ema_slope"] if ok else 0)
        # 6. the time of day (the bar's close)
        m = dv.minute_et(close_ts - 60) + 1
        raw["close_min"] = m
        if _in(m, cfg["tod"]["prime"]):
            add("time", "tod", True, "am" if m < 720 else "pm", w["tod_prime"])
        elif _in(m, cfg["tod"]["lunch"]):
            add("time", "tod", False, "lunch", w["tod_lunch"])
        elif dv.OPEN_M < m <= dv.close_m(close_ts - 60):
            add("time", "tod", False, "rth", w["tod_other"])
        else:
            add("time", "tod", False, "out")
        mx = pillar_max(cfg)
        score = int(round(sum(pts.values())))
        conf = sum(1 for p in PILLARS if mx[p] and pts[p] >= th["conf_frac"] * mx[p] - 1e-9)
        adr = self.adr(i)
        return {"v": cfg["version"], "score": score, "conf": conf, "tier": tier_of(score, conf, cfg),
                "p": [pts[p] for p in PILLARS], "why": why,
                "raw": {k: (round(x, 5) if isinstance(x, float) else x) for k, x in raw.items()},
                "adr": round(adr, 5) if adr else None}


def session_end(close_ts):
    """When the session of the bar closing at close_ts closes (16:00 New York, or the early close)."""
    return close_ts + (dv.close_m(close_ts - 60) - (dv.minute_et(close_ts - 60) + 1)) * 60


def first_touch(b1, entry, dist, side, start_ts, end_ts):
    """The first touch from entry of +dist (a win) or -dist (a loss) in the mark's direction (side "floor": up is the
    win; "ceiling": down), on the 1-minute bars starting at start_ts up to end_ts (both in one bar: a loss): ("win" |
    "loss" | "timeout", minutes), or None while the window is not over."""
    if not dist or not entry:
        return None
    up, dn = entry + dist, entry - dist
    seen, inside = None, False
    for b in b1:
        if b[0] < start_ts:
            continue
        if b[0] >= end_ts:
            seen = b[0]
            break
        inside = True
        hit_up, hit_dn = b[2] >= up, b[3] <= dn
        mins = int((b[0] - start_ts) // 60) + 1
        if side == "floor":
            if hit_dn:
                return "loss", mins
            if hit_up:
                return "win", mins
        else:
            if hit_up:
                return "loss", mins
            if hit_dn:
                return "win", mins
        seen = b[0]
    if inside and seen is not None and seen + 60 >= end_ts:  # (1.615: a window whose bars are gone is never a timeout)
        return "timeout", int((end_ts - start_ts) // 60)
    return None


def compact(q):
    """The score as the page gets it: {"s": score, "c": confluence, "t": tier, "p": [points], "w": "+spring|-cw|
    +near:pf:42.50|..."} (each reason "+" or "-", its code, its value; the page words them). Its raw values left for
    the log."""
    if not q:
        return None
    return {"v": q["v"], "s": q["score"], "c": q["conf"], "t": q["tier"], "p": q["p"],
            "w": "|".join(("+" if ok else "-") + code + (":" + val if val else "") for code, ok, val, _ in q["why"])}


def adr_of(bars, day, cfg=QUALITY_V1):
    """The average regular-hours range of the sessions before `day` in these bars (any timeframe): up to adr_days of
    them, None with fewer than adr_min_days."""
    o = cfg["outcome"]
    hl = {}
    for b in bars:
        if dv.rth_minute(b[0]):
            d = dv.day_of(b[0])
            if d < day:
                h = hl.get(d)
                hl[d] = (b[2], b[3]) if h is None else (max(h[0], b[2]), min(h[1], b[3]))
    rs = [hl[d][0] - hl[d][1] for d in sorted(hl)[-o["adr_days"]:]]
    return sum(rs) / len(rs) if len(rs) >= o["adr_min_days"] else None


def forward(b1, entry, side, start_ts, end_ts):
    """The signed returns (%, in the mark's direction) 15 / 30 / 60 minutes after start_ts (cut at end_ts) and the
    best / worst move within the window (MFE / MAE, %): {"f15", "f30", "f60", "mfe", "mae"}; a value None while its
    minutes are not in."""
    sg = 1 if side == "floor" else -1
    win = [b for b in b1 if start_ts <= b[0] < end_ts]
    by = {b[0]: b for b in win}
    out = {}
    for n in (15, 30, 60):
        t = min(start_ts + n * 60, end_ts) - 60
        z = by.get(t)
        out[f"f{n}"] = round((z[4] / entry - 1) * 100 * sg, 4) if z and entry else None
    if win and entry and win[-1][0] + 60 >= end_ts:
        hi, lo = max(b[2] for b in win), min(b[3] for b in win)
        out["mfe"] = round(((hi if sg > 0 else lo) / entry - 1) * 100 * sg, 4)
        out["mae"] = round(((lo if sg > 0 else hi) / entry - 1) * 100 * sg, 4)
    else:
        out["mfe"] = out["mae"] = None
    return out


SCHEMA = ("CREATE TABLE IF NOT EXISTS radar_quality (id INTEGER PRIMARY KEY AUTOINCREMENT, k TEXT UNIQUE, sym TEXT, "
          "tf TEXT, preset TEXT, spring INTEGER, ts REAL, side TEXT, kind TEXT, level REAL, day TEXT, close_ts REAL, "
          "lock_ts REAL, lock_delay_sec REAL, at_ts REAL, v TEXT, score INTEGER, conf INTEGER, tier TEXT, "
          "pillars TEXT, why TEXT, raw TEXT, entry REAL, adr5 REAL, dist REAL, o_kind TEXT, o_min INTEGER, "
          "f15 REAL, f30 REAL, f60 REAL, mfe REAL, mae REAL, resolved INTEGER DEFAULT 0)",
          "CREATE INDEX IF NOT EXISTS radar_quality_res ON radar_quality(resolved, id)",
          "CREATE INDEX IF NOT EXISTS radar_quality_ts ON radar_quality(close_ts)")
FRESH_LOG = 120  # seconds past its lock a mark is still "live" (one read late after a restart is history, never logged)
LOG_EVERY = 60
LOG_AT_SEC = 40  # the second of the minute the watchlist's charts are read (after LOCK_GRACE: the minute's marks locked)
RANDOM_P = 0.1  # (the chaos review) the chance a followed stock gets a random baseline row in a minute: the marks' control
LOCK_WAIT = 0.25  # seconds the log waits for the radar's lock before skipping a chart (never in a trade's way)
STREAM_FRESH = 30


class Worker:
    """(the chaos review) One thread of its own for the signal quality: the scores of new marks (the live first) and
    the log's minute, never on the radar's lock or the trading loop. sync: at once (the tests)."""

    def __init__(self, sync=False):
        self.sync = sync
        self.q = queue.PriorityQueue()
        self.n = 0
        self._t, self._lock = None, threading.Lock()
        self.busy = set()

    def put(self, prio, fn, tag=None):
        if self.sync:
            fn()
            return
        if tag is not None:
            with self._lock:
                if tag in self.busy:  # (one of its kind waiting already: never a pile-up)
                    return
                self.busy.add(tag)
        with self._lock:
            self.n += 1
            self.q.put((prio, self.n, fn, tag))
            if self._t is None or not self._t.is_alive():
                self._t = threading.Thread(target=self._run, daemon=True, name="radar-quality")
                self._t.start()

    def _run(self):
        while True:
            _, _, fn, tag = self.q.get()
            try:
                fn()
            except Exception as e:
                log.warning("Signal quality: %s", e)
            finally:
                if tag is not None:
                    with self._lock:
                        self.busy.discard(tag)


class QualityLog:
    """The live marks' scores and their outcomes, in the Atlas store's radar_quality table, written on the signal
    quality's own thread. Once a minute it also reads the watchlist's 1m / 5m charts (their marks locked even with the
    page closed) - only a stock whose IBKR minutes are fresh and whose past bars came from IBKR (never a Yahoo call),
    and only when the radar's lock is free within LOCK_WAIT - and adds a random baseline row now and then (kind
    "random": a random side at a random minute, graded the same way: what a mark's outcome is compared with)."""

    def __init__(self, radar, store=None, clock=time.time, rng=None):
        self.radar, self.clock = radar, clock
        self.rng = rng or random.Random()
        self._x = getattr(store, "_x", None) if store is not None else None
        self.q, self.qlock = [], threading.Lock()
        self._read_at, self._grade_at = 0.0, 0.0
        if self._x:
            for sql in SCHEMA:
                self._x(sql)

    def mark(self, sym, tf, preset, spring, s, now):
        """A mark just locked and scored (s["q"]: score()'s): kept when it is live and in the regular session."""
        q = s.get("q") or {}
        m = (q.get("raw") or {}).get("close_min")
        close_ts = s["ts"] + (300 if tf == "5m" else 60)
        if (tf not in ("1m", "5m") or not q or now - (s.get("at") or 0) > FRESH_LOG or m is None
                or not dv.OPEN_M < m <= dv.close_m(close_ts - 60)):
            return
        with self.qlock:
            self.q.append((sym, tf, preset, bool(spring), dict(s), now))
            del self.q[:-500]

    def kick(self, worker, now=None):
        """The radar's loop, every 2 s: the log's minute queued on the signal quality's thread (never run here)."""
        worker.put(5, lambda: self.tick(now), tag="log")

    def tick(self, now=None):
        try:
            self._tick(now or self.clock())
        except Exception as e:
            log.warning("Signal quality: %s", e)

    def _fresh(self, sym, now):
        from . import radar as rd
        x = (getattr(self.radar, "_stream", None) or {}).get(sym) or {}
        return bool(x.get("bars")) and now - (x.get("at") or 0) < min(STREAM_FRESH, rd.STALE_AFTER)

    def _tick(self, now):
        R = self.radar
        from . import radar as rd
        if rd.session_state(now, False) == "open" and now - self._read_at >= LOG_EVERY - 5 and int(now) % 60 >= LOG_AT_SEC:
            self._read_at = now
            S = R.semi.settings() if getattr(R, "semi", None) is not None else {"preset": "balanced", "spring": True}
            for sym in R.settings().get("symbols") or []:
                if not self._fresh(sym, now):
                    continue
                for tf in ("1m", "5m"):
                    if (sym, tf, "ibkr") not in R._hist:  # (never a chart that would go to Yahoo)
                        continue
                    if not R.lock.acquire(timeout=LOCK_WAIT):
                        continue
                    try:
                        R.chart(sym, tf, S.get("preset", "balanced"), S.get("spring", True), 0, now)
                    except Exception as e:
                        log.warning("Signal quality: chart %s %s: %s", sym, tf, e)
                    finally:
                        R.lock.release()
                if self.rng.random() < RANDOM_P:
                    self._random(sym, now)
        self._write()
        if now - self._grade_at >= 60:
            self._grade_at = now
            self.grade(now)

    def _adr(self, sym, day):
        """ADR5 from the radar's 5-minute past bars (20 sessions: the same for a 1m and a 5m mark), else from its
        1-minute ones (1.615: the five sessions they hold are enough for ADR5; the 5m bars are read only when a 5m chart
        is open, so without this the random baseline rows had no ADR and were never graded), else None."""
        R = self.radar
        for tf in ("5m", "1m"):
            got = R._hist.get((sym, tf, "ibkr")) or R._hist.get((sym, tf, "yahoo"))
            a = adr_of(got[1], day) if got else None
            if a:
                return a
        return None

    def _random(self, sym, now):
        """A random baseline row: the last closed minute of a followed stock, a random side."""
        b1 = [b for b in ((self.radar._stream.get(sym) or {}).get("bars") or []) if b[0] + 60 <= now]
        if not b1 or not self._x:
            return
        b = b1[-1]
        m = dv.minute_et(b[0]) + 1
        if not dv.OPEN_M < m <= dv.close_m(b[0]):
            return
        side = "floor" if self.rng.random() < 0.5 else "ceiling"
        adr = self._adr(sym, dv.day_of(b[0]))
        dist = round(adr * QUALITY_V1["outcome"]["adr_frac"], 5) if adr else None
        from . import radar as rd
        self._x("INSERT OR IGNORE INTO radar_quality (k, sym, tf, preset, spring, ts, side, kind, level, day, close_ts, "
                "lock_ts, entry, adr5, dist, raw, resolved) VALUES (?, ?, '1m', 'random', 0, ?, ?, 'random', ?, ?, ?, ?, ?, ?, "
                "?, ?, ?)",
                (f"{sym}|random|{int(b[0])}", sym, b[0], side, b[4], rd.ny(b[0]).date().isoformat(), b[0] + 60, now,
                 b[4], adr, dist, json.dumps({"close_min": m}), 0))

    def _write(self):
        with self.qlock:
            jobs, self.q = self.q, []
        if not self._x:
            return
        from . import radar as rd
        for sym, tf, preset, spring, s, now in jobs:
            q = s["q"]
            period = 300 if tf == "5m" else 60
            close_ts = s["ts"] + period
            entry = (q.get("raw") or {}).get("close")
            adr = self._adr(sym, dv.day_of(s["ts"])) or q.get("adr")
            dist = round(adr * QUALITY_V1["outcome"]["adr_frac"], 5) if adr else None
            k = f"{sym}|{tf}|{preset}|{int(spring)}|{int(s['ts'])}|{s['side']}"
            try:
                # (lock_ts: when the radar first locked it, the first read of the chart after its bar was final;
                #  at_ts: the time the page counts its 30 seconds from, held to the bar's close + LOCK_GRACE)
                self._x("INSERT OR IGNORE INTO radar_quality (k, sym, tf, preset, spring, ts, side, kind, level, day, "
                        "close_ts, lock_ts, lock_delay_sec, at_ts, v, score, conf, tier, pillars, why, raw, entry, adr5, "
                        "dist, resolved) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (k, sym, tf, preset, int(spring), s["ts"], s["side"], s.get("kind"), s.get("level"),
                         rd.ny(s["ts"]).date().isoformat(), close_ts, round(now, 3), round(now - close_ts, 3),
                         s.get("at"), q.get("v"), q.get("score"), q.get("conf"), q.get("tier"),
                         json.dumps(dict(zip(PILLARS, q.get("p") or [])), ensure_ascii=False),
                         json.dumps(q.get("why"), ensure_ascii=False), json.dumps(q.get("raw"), ensure_ascii=False),
                         entry, adr, dist, 0 if dist else 1))
            except Exception as e:
                log.warning("Signal quality: log %s: %s", k, e)

    def _bars(self, sym):
        R = self.radar
        by = {}
        hist = (R._hist.get((sym, "1m", "ibkr")) or R._hist.get((sym, "1m", "yahoo")))
        for b in (hist[1] if hist else []):
            by[int(b[0])] = tuple(b[:6])
        for b in ((R._stream or {}).get(sym) or {}).get("bars") or []:
            by[int(b[0])] = tuple(b[:6])
        return [by[t] for t in sorted(by)]

    def grade(self, now, limit=300):
        """The first touch of 0.25 x ADR5 from the mark bar's close within 60 minutes (cut at the session's close), the
        returns 15 / 30 / 60 minutes on and the MFE / MAE: once the window is over (its last minute closed)."""
        if not self._x:
            return
        o = QUALITY_V1["outcome"]
        rows = self._x("SELECT id, sym, side, close_ts, entry, dist FROM radar_quality WHERE resolved = 0 AND close_ts < ? "
                       "ORDER BY id LIMIT ?", (now - 60, limit))
        from . import radar as rd
        bars, adrs = {}, {}
        for i, sym, side, close_ts, entry, dist in rows:
            try:
                end = min(close_ts + o["minutes"] * 60, session_end(close_ts))
                if not dist:  # (1.615: a row written without an ADR (the 5m bars not read): found now, if it can be)
                    day = dv.day_of(close_ts - 60)
                    if (sym, day) not in adrs:
                        adr = self._adr(sym, day)
                        if not adr:  # (the same stock's marks of that very session carry the same ADR: the sessions before it)
                            got = self._x("SELECT adr5 FROM radar_quality WHERE sym = ? AND day = ? AND kind != 'random' "
                                          "AND adr5 > 0 ORDER BY id LIMIT 1", (sym, rd.ny(close_ts - 60).date().isoformat()))
                            adr = got[0][0] if got else None
                        adrs[(sym, day)] = adr
                    adr = adrs[(sym, day)]
                    if not adr:
                        if now - end > 2 * 86400:  # (none came within two days: let go, never graded)
                            self._x("UPDATE radar_quality SET resolved = 1, o_kind = 'none' WHERE id = ?", (i,))
                        continue
                    dist = round(adr * QUALITY_V1["outcome"]["adr_frac"], 5)
                    self._x("UPDATE radar_quality SET adr5 = ?, dist = ? WHERE id = ?", (adr, dist, i))
                if now < end + 90:  # (the window's last minute not surely closed yet: never a timeout too early)
                    continue
                b1 = bars.get(sym)
                if b1 is None:
                    b1 = bars[sym] = self._bars(sym)
                got = first_touch(b1, entry, dist, side, close_ts, end)
                fw = forward(b1, entry, side, close_ts, end)
                if got is None:
                    if now - end > 2 * 86400:  # (its bars never came: let go)
                        self._x("UPDATE radar_quality SET resolved = 1, o_kind = 'none' WHERE id = ?", (i,))
                    continue
                self._x("UPDATE radar_quality SET o_kind = ?, o_min = ?, f15 = ?, f30 = ?, f60 = ?, mfe = ?, mae = ?, "
                        "resolved = 1 WHERE id = ?", (got[0], got[1], fw["f15"], fw["f30"], fw["f60"], fw["mfe"],
                                                      fw["mae"], i))
            except Exception as e:
                log.warning("Signal quality: grade %s: %s", i, e)
