"""The owner brain ("מוח הבעלים"), phase 1: every owner action under the radar / semi-automatic tab, and what he chose
not to do, each with a strictly causal snapshot of the market (the owner & advisor's spec, 18.12.2026, Part 2).
RECORDING ONLY: nothing here places, changes or cancels an order, and nothing here can stop one (every hook is wrapped;
a failure is a log line).

Events (polybot/owner_brain_schema.md): ARM / DISARM (with an UNARMED_PEER row for every other stock on the radar, the same
decision_group_id), ENTRY_ARMED_FLOOR / ENTRY_MANUAL_ICON (via the flame or the trading mode), IGNORED_SIGNAL (a mark on
an unarmed stock he did not enter on), HOLD_TICK (every 3 minutes of an open position), MANUAL_ADD, DRAG_SL, DRAG_TP,
MANUAL_CLOSE, AUTO_EXIT_CEILING, AUTO_EXIT_STOP.

Causal: the features come from 1-minute bars closed by the event's minute (discovery.upto; the marks detected on those
bars only) and the quote as it stood at the event (dropped when older than 15 s). The work is done on a thread of its
own: a hook only takes the quote and queues the event. Outcomes are graded later in the background, from the bars after.
"""
import csv
import io
import json
import logging
import os
import queue
import sqlite3
import threading
import time
import uuid
import zipfile

from . import discovery as dv
from . import floor_ceiling_detector as fcd
from . import radar as rd

log = logging.getLogger("polybot")

IDENT = ("id", "ts", "time_ny", "day", "event_type", "sym", "decision_group_id", "mode", "entry_source", "via",
         "direction", "size_usd", "trade_ref")
CTX = ("trigger_tf", "preset", "entry_usd", "auto_exit_ceiling", "single_shot", "sig_side", "sig_tf", "sig_bars_ago",
       "sig_secs_ago", "time_in_trade_sec", "unrealized_pnl_usd", "unrealized_pnl_pct", "adds_so_far", "dist_to_stop_pct",
       "new_floor_formed_since_entry", "ceiling_fired_since_entry", "old_px", "new_px", "exit_reason")
FEATS = ("bid", "ask", "spread_bps", "book_imbalance", "last_floor_1m_bars_ago", "last_ceiling_1m_bars_ago",
         "last_floor_5m_bars_ago", "last_ceiling_5m_bars_ago", "last_pattern", "dist_from_last_floor_pct", "vol_ratio_20",
         "wick_ratio", "close_pos_in_bar", "above_vwap", "dist_vwap_atr", "above_ema20_1m", "above_ema20_5m",
         "above_ema20_15m", "ema20_slope_5m", "ret_5m", "ret_15m", "day_change_pct", "atr14_pct", "minutes_since_open",
         "dist_day_high_pct", "dist_day_low_pct", "dist_orh_15m_pct", "dist_orl_15m_pct", "dist_prev_day_close_pct",
         "qqq_above_vwap", "qqq_ret_1m", "qqq_ret_5m", "qqq_ret_15m", "spy_above_vwap", "spy_ret_5m",
         "relative_strength_vs_qqq_15m")
# (1.610: the signal quality v1 of the newest mark locked by the event on its timeframe, signal_quality.py; the CSV's
#  last columns, after the outcomes: a reader by position unchanged)
QFEATS = ("sig_q_score", "sig_q_conf", "sig_q_tier", "sig_q_pillars", "sig_q_side", "sig_q_secs_ago")
OUTS = ("pnl_usd", "pnl_pct", "win", "mfe_pct", "mae_pct", "exit_reason", "hold_sec", "markout_5m_pct", "markout_15m_pct",
        "markout_30m_pct", "fwd_15m_pct", "fwd_30m_pct", "floor_win_30m")
COLUMNS = IDENT + CTX + tuple("f_" + k for k in FEATS) + tuple("o_" + k for k in OUTS) + tuple("f_" + k for k in QFEATS)
ENTRIES = ("ENTRY_ARMED_FLOOR", "ENTRY_MANUAL_ICON")
EXITS = ("MANUAL_CLOSE", "AUTO_EXIT_CEILING", "AUTO_EXIT_STOP")
FORWARD = ("ARM", "UNARMED_PEER", "IGNORED_SIGNAL", "HOLD_TICK", "DISARM")
HOLD_EVERY = 180.0  # seconds between two HOLD_TICK rows of an open position
IGNORE_AFTER = 60.0  # seconds after a mark's lock with no entry: the owner skipped it
QUOTE_STALE = 15.0
WIN_PCT = 0.3  # floor_win_30m: +0.3% before -0.3%
SCHEMA = ("CREATE TABLE IF NOT EXISTS owner_brain (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, day TEXT, "
          "event_type TEXT, sym TEXT, grp TEXT, trade_ref TEXT, row TEXT, feats TEXT, outcome TEXT, "
          "graded INTEGER DEFAULT 0)",
          "CREATE INDEX IF NOT EXISTS owner_brain_ts ON owner_brain(ts)",
          "CREATE INDEX IF NOT EXISTS owner_brain_graded ON owner_brain(graded, id)",
          "CREATE INDEX IF NOT EXISTS owner_brain_ref ON owner_brain(trade_ref)")


def _pct(a, b):
    return None if a is None or not b else round((a - b) / b * 100, 4)


def _b(x):
    return None if x is None else (1 if x else 0)


# ---------- the features (pure: the tests' own) ----------
def marks_of(b1, close_ts, preset="balanced", spring=True):
    """The floors and ceilings of the 1-minute bars closed by close_ts, and of their 5-minute bars: ([1m], [5m]), each
    mark with its "close": when its bar closed (it could not be known before)."""
    b = dv.upto(b1, close_ts)[-400:]
    b5 = dv.agg(dv.upto(b1, close_ts), 5, close_ts)[-200:]
    out = []
    for bars, period in ((b, 60), (b5, 300)):
        try:
            sigs = fcd.detect([tuple(x[:6]) for x in bars], preset, spring, True) if bars else []
        except Exception as e:
            log.warning("Owner brain: detect: %s", e)
            sigs = []
        idx = {x[0]: i for i, x in enumerate(bars)}
        out.append([dict(s, close=s["ts"] + period, ago=len(bars) - 1 - idx.get(s["ts"], len(bars) - 1)) for s in sigs])
    return out[0], out[1]


def features(b1, close_ts, quote, ctx, preset="balanced", spring=True, ts=None):
    """The event's snapshot: everything from b1's bars closed by close_ts (the event's minute), the quote at the event."""
    f0 = dv.snapshot("", "1m", b1, close_ts, "floor", None, None, quote, ctx, ts or close_ts)
    close = f0.get("bar_close")
    m1, m5 = marks_of(b1, close_ts, preset, spring)
    last = lambda ms, side: next((m for m in reversed(ms) if m["side"] == side), None)
    fl1, ce1, fl5, ce5 = last(m1, "floor"), last(m1, "ceiling"), last(m5, "floor"), last(m5, "ceiling")
    newest = max(m1, key=lambda m: m["ts"]) if m1 else None
    f = {k: f0.get(k) for k in ("bid", "ask", "spread_bps", "book_imbalance", "vol_ratio_20", "wick_ratio",
                                 "close_pos_in_bar", "dist_vwap_atr", "ema20_slope_5m", "ret_5m", "ret_15m", "atr14_pct",
                                 "minutes_since_open", "qqq_ret_1m", "qqq_ret_5m", "qqq_ret_15m", "spy_ret_5m")}
    for k in ("above_vwap", "above_ema20_1m", "above_ema20_5m", "above_ema20_15m", "qqq_above_vwap", "spy_above_vwap"):
        f[k] = _b(f0.get(k))
    f.update({"last_floor_1m_bars_ago": fl1["ago"] if fl1 else None, "last_ceiling_1m_bars_ago": ce1["ago"] if ce1 else None,
              "last_floor_5m_bars_ago": fl5["ago"] if fl5 else None, "last_ceiling_5m_bars_ago": ce5["ago"] if ce5 else None,
              "last_pattern": newest.get("kind") if newest else None,
              "dist_from_last_floor_pct": _pct(close, fl1["level"]) if fl1 and close else None,
              "day_change_pct": _pct(close, f0.get("prev_day_close")),
              "dist_day_high_pct": _pct(close, f0.get("day_high")), "dist_day_low_pct": _pct(close, f0.get("day_low")),
              "dist_orh_15m_pct": _pct(close, f0.get("orh_15m")), "dist_orl_15m_pct": _pct(close, f0.get("orl_15m")),
              "dist_prev_day_close_pct": _pct(close, f0.get("prev_day_close")),
              "relative_strength_vs_qqq_15m": (round(f0["ret_15m"] - f0["qqq_ret_15m"], 4)
                                               if f0.get("ret_15m") is not None and f0.get("qqq_ret_15m") is not None
                                               else None)})
    return f, m1, m5


def forward_of(b1, ts, minutes):
    """The return from the close of the event's minute to `minutes` later (None while unknown)."""
    t0 = int(ts) // 60 * 60
    by = {b[0]: b for b in b1}
    a, z = by.get(t0 - 60), by.get(t0 - 60 + minutes * 60)
    return _pct(z[4], a[4]) if a and z else None


def floor_win(b1, ts, preset="balanced", spring=True, minutes=30, pct=WIN_PCT):
    """(o_floor_win_30m) 1 when a floor locked within `minutes` after the event whose long, entered at the next minute's
    open, reached +pct% before -pct% within the window; 0 when none did; None while the window is not over."""
    t0 = int(ts) // 60 * 60
    end = t0 + minutes * 60
    if not b1 or b1[-1][0] + 60 < end:
        return None
    win = [b for b in b1 if b[0] < end]
    for s in [m for m in marks_of(win, end, preset, spring)[0] if m["side"] == "floor" and m["close"] > t0]:
        after = [b for b in win if b[0] >= s["close"]]
        if not after:
            continue
        e = after[0][1]
        for b in after:
            if b[3] <= e * (1 - pct / 100):
                break
            if b[2] >= e * (1 + pct / 100):
                return 1
    return 0


class OwnerBrain:
    def __init__(self, atlas, clock=time.time):
        self.atlas, self.clock = atlas, clock
        store = getattr(atlas, "store", None)
        self._x = store._x if store is not None else None
        # (its long reads (the grading, the export) on a read-only connection of its own: never the store's lock or its
        #  read connection, both on real money's way to an order; the chaos review)
        self._rpath = getattr(store, "path", None)
        self._rdb, self._rlock = None, threading.Lock()
        if self._x:
            for sql in SCHEMA:
                self._x(sql)
        self.q = queue.Queue()
        self.sync = False  # (the tests: an event's snapshot taken at once)
        self._thread, self._tlock = None, threading.Lock()
        self._hold_at = {}  # trade_ref -> the last HOLD_TICK
        self._ign = {}  # (sym, ts, side) -> {"at", "quote", "seen"}: a mark on an unarmed stock, waiting
        self._ign_done = {}  # (sym, ts, side) -> None, oldest first (a dict: trimmed by age, never at random)
        self._live = {}  # radar trade id -> its row while open (its stop-out written when it closes)
        self._closing = set()  # trade refs whose close was the owner's or the ceiling's (never also a stop-out)
        self._grade_at = 0.0

    def _r(self, sql, args=()):
        with self._rlock:
            if self._rdb is None and self._rpath and os.path.exists(self._rpath):
                try:
                    self._rdb = sqlite3.connect(f"file:{self._rpath}?mode=ro", uri=True, check_same_thread=False, timeout=10)
                except Exception as e:
                    log.warning("Owner brain: read connection: %s", e)
                    self._rpath = None
            if self._rdb is not None:
                return self._rdb.execute(sql, args).fetchall()
        return self._x(sql, args)  # (no file of its own: the tests' store in memory)

    # ---------- what it reads ----------
    @property
    def radar(self):
        return getattr(self.atlas, "radar", None)

    def _semi(self):
        return getattr(self.radar, "semi", None)

    def _trade(self):
        return getattr(self.radar, "trade", None)

    def _settings(self):
        S = self._semi()
        return S.settings() if S is not None else {"tf": "1m", "preset": "balanced", "spring": True}

    def _quote(self, sym, ts):
        x = (getattr(self.radar, "_stream", None) or {}).get(sym) or {}
        at = x.get("quote_at") or x.get("at")
        if not at or ts - at > QUOTE_STALE or at > ts + 1:  # (never a quote from after the event)
            return {"bid": None, "ask": None, "bid_size": None, "ask_size": None}
        return {"bid": x.get("bid"), "ask": x.get("ask"), "bid_size": x.get("bid_size"), "ask_size": x.get("ask_size")}

    def _bars(self, sym):
        """The symbol's regular-session 1-minute bars: the radar's past days, then today's from IBKR's stream (the forming
        one included: upto() drops what had not closed by an event's minute)."""
        R = self.radar
        by = {}
        if R is not None:
            hist = (getattr(R, "_hist", {}) or {}).get((sym, "1m", "ibkr")) or (getattr(R, "_hist", {}) or {}).get((sym, "1m", "yahoo"))
            for b in (hist[1] if hist else []):
                by[int(b[0])] = tuple(b) + (0.0,) * (6 - len(b))
            for b in ((getattr(R, "_stream", {}) or {}).get(sym) or {}).get("bars") or []:
                by[int(b[0])] = tuple(b) + (0.0,) * (6 - len(b))
        if not by:  # (QQQ and SPY, and the black box's own stocks: its 1-minute bars)
            D = getattr(self.atlas, "discovery", None)
            for b in (getattr(D, "b1", None) or {}).get(sym) or []:
                by[int(b[0])] = tuple(b)
        return [by[t] for t in sorted(by) if dv.rth_minute(t)]

    def _ctx(self, close_ts):
        D = getattr(self.atlas, "discovery", None)
        b = getattr(D, "b1", None) or {}
        return {k: dv.ctx_of(b.get(k) or self._bars(k), close_ts) for k in ("QQQ", "SPY")}

    # ---------- the hooks (never raise) ----------
    def record(self, event_type, sym, ts=None, pos=None, **ctx):
        """An event: its quote taken now, its snapshot made on the brain's thread. pos: the position it is about
        (position()), its in-trade context added."""
        self.commit(self.snap(event_type, sym, ts, pos, **ctx))

    def snap(self, event_type, sym, ts=None, pos=None, **ctx):
        """An action's event as it stood before the action (its time, quote and position), written by commit() once
        the action went through, or let go by drop(): a refused action never written. A close marks its trade at once
        (its fill, even before the answer, is never a stop-out)."""
        try:
            ts = float(ts or self.clock())
            sym = str(sym or "").upper()
            if pos and event_type in ("MANUAL_CLOSE", "AUTO_EXIT_CEILING"):
                self._closing.add(pos["trade_ref"])
            return {"event_type": event_type, "sym": sym, "ts": ts, "ctx": dict(ctx), "quote": self._quote(sym, ts),
                    "pos": pos}
        except Exception as e:
            log.warning("Owner brain: %s %s: %s", event_type, sym, e)
            return None

    def commit(self, job):
        try:
            if job:
                self._put(job)
        except Exception as e:
            log.warning("Owner brain: commit: %s", e)

    def drop(self, job):
        if job and job.get("pos"):
            self._closing.discard(job["pos"].get("trade_ref"))

    def _put(self, job):
        if self.sync:
            self._process(job)
        else:
            self.q.put(job)
            self._start()

    def arm(self, sym, on, ts=None):
        """ARM (with an UNARMED_PEER row for every other stock on the radar not armed, the same decision group) or
        DISARM, the owner's checkbox."""
        try:
            ts = float(ts or self.clock())
            S = self._settings()
            ctx = {"trigger_tf": S.get("tf"), "preset": S.get("preset"), "entry_usd": S.get("entry_usd"),
                   "auto_exit_ceiling": _b(S.get("auto_exit")), "single_shot": _b(S.get("single_shot"))}
            if not on:
                self.record("DISARM", sym, ts, **ctx)
                return
            grp = uuid.uuid4().hex[:12]
            self.record("ARM", sym, ts, decision_group_id=grp, **ctx)
            semi = self._semi()
            armed = set(getattr(semi, "armed", {}) or {})
            for peer in (self.radar.settings().get("symbols") or []) if self.radar is not None else []:
                if peer != str(sym).upper() and peer not in armed:
                    self.record("UNARMED_PEER", peer, ts, decision_group_id=grp, **ctx)
        except Exception as e:
            log.warning("Owner brain: arm %s: %s", sym, e)

    def position(self, sym, where=None):
        """The open position in sym the owner sees (the semi robot's SIM, or a radar trade): {"trade_ref", "mode",
        "side", "avg", "qty", "stop", "adds", "entry_ts"}; None when there is none. where: "trade" (the trading mode's
        buttons: its radar trade only), "sim" (the semi robot's SIM only); None: SIM first."""
        try:
            semi = self._semi()
            p = (semi._sim() if semi is not None and where != "trade" else {}).get(sym)
            if p and p.get("qty"):
                return {"trade_ref": f"sim:{sym}:{int(p.get('entry_ts') or 0)}", "mode": "SIM", "side": p.get("side") or "long",
                        "avg": p.get("avg"), "qty": p.get("qty"), "stop": p.get("stop"), "adds": p.get("adds", 0),
                        "entry_ts": p.get("entry_ts")}
            T = self._trade()
            r = T.open_row(sym) if T is not None and where != "sim" else None
            if r:
                return self._row_pos(r)
        except Exception as e:
            log.warning("Owner brain: position %s: %s", sym, e)
        return None

    @staticmethod
    def _row_pos(r):
        return {"trade_ref": f"live:{r['id']}", "mode": "PAPER" if r.get("mode") == "paper" else "LIVE",
                "side": r.get("side") or "long", "avg": r.get("avg"), "qty": r.get("qty") or r.get("entry_qty"),
                "stop": r.get("stop_px"), "adds": len((r.get("ids") or {}).get("adds") or []), "entry_ts": r.get("opened")}

    def entry(self, sym, source, pos, via=None, ts=None):
        """ENTRY_ARMED_FLOOR (source "armed") or ENTRY_MANUAL_ICON (the flame, the trading mode)."""
        if not pos:
            return
        armed = source == "armed"
        self.record("ENTRY_ARMED_FLOOR" if armed else "ENTRY_MANUAL_ICON", sym, ts or pos.get("entry_ts"), pos=pos,
                    entry_source="ARMED_FLOOR" if armed else "MANUAL_ICON", via=None if armed else (via or source),
                    size_usd=round((pos.get("avg") or 0) * (pos.get("qty") or 0), 2))

    def act(self, event_type, sym, ts=None, pos=None, **ctx):
        """MANUAL_ADD / DRAG_SL / DRAG_TP / MANUAL_CLOSE / AUTO_EXIT_* on the position open now."""
        pos = pos or self.position(str(sym or "").upper())
        self.record(event_type, sym, ts, pos=pos, **ctx)

    # ---------- the brain's thread ----------
    def _start(self):
        with self._tlock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, daemon=True, name="owner-brain")
                self._thread.start()

    def _run(self):
        while True:
            job = self.q.get()
            try:
                self._process(job)
            except Exception as e:
                log.warning("Owner brain: %s: %s", job.get("event_type", "grade"), e)

    def _process(self, job):
        if "grade" in job:
            self.grade(job["grade"])
            return
        ts, sym, et = job["ts"], job["sym"], job["event_type"]
        S = self._settings()
        preset, spring = S.get("preset", "balanced"), S.get("spring", True)
        close_ts = int(ts) // 60 * 60
        b1 = self._bars(sym)
        f, m1, m5 = features(b1, close_ts, job["quote"], self._ctx(close_ts), preset, spring, ts)
        f.update(self._sig_q(sym, ts, job["ctx"].get("sig_tf") or S.get("tf") or "1m", preset, job["ctx"].get("sig_side")))
        row = {k: None for k in IDENT + CTX}
        row.update({"ts": round(ts, 3), "time_ny": rd.ny(ts).strftime("%Y-%m-%d %H:%M:%S"), "day": rd.ny(ts).date().isoformat(),
                    "event_type": et, "sym": sym})
        row.update({k: v for k, v in job["ctx"].items() if k in row})
        pos = job.get("pos")
        if pos:
            row.update({"trade_ref": pos.get("trade_ref"), "mode": pos.get("mode"),
                        "direction": "SHORT" if pos.get("side") == "short" else "LONG"})
            if et not in ENTRIES:
                row.update(self._in_trade(pos, ts, job["quote"], m1, b1, close_ts))
        if et == "ENTRY_MANUAL_ICON":
            # (the mark he may have entered on: the newest locked within the last 5 bars of 1m or 5m)
            near = [(m, "1m") for m in m1 if m["ago"] < 5] + [(m, "5m") for m in m5 if m["ago"] < 5]
            if near:
                m, tf = max(near, key=lambda x: x[0]["close"])
                row.update({"sig_side": m["side"], "sig_tf": tf, "sig_bars_ago": m["ago"], "sig_secs_ago": round(ts - m["close"], 1)})
        if self._x:
            self._x("INSERT INTO owner_brain (ts, day, event_type, sym, grp, trade_ref, row, feats, outcome, graded) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
                    (ts, row["day"], et, sym, row.get("decision_group_id"), row.get("trade_ref"), json.dumps(row),
                     json.dumps(f), json.dumps({})))

    def _sig_q(self, sym, ts, tf, preset, side=None):
        """(1.610) The signal quality v1 of the newest mark on sym's tf chart locked by ts (at most 5 bars before it):
        the radar's own score, made at the mark's lock (causal). Its fields None when there is none."""
        out = {"sig_q_score": None, "sig_q_conf": None, "sig_q_tier": None, "sig_q_pillars": None, "sig_q_side": None,
               "sig_q_secs_ago": None}
        try:
            period = 300 if tf == "5m" else 60
            best = None
            for key, book in list((getattr(self.radar, "_locked", {}) or {}).items()):
                if key[0] != sym or key[1] != tf or key[2] != preset:
                    continue
                for (mts, mside), m in list(book["sigs"].items()):
                    at = m.get("at") or 0
                    if not m.get("q") or at > ts + 1 or ts - at > 5 * period or (side and mside != side):
                        continue
                    if best is None or mts > best["ts"]:
                        best = m
            if best:
                q = best["q"]
                out.update({"sig_q_score": q.get("s"), "sig_q_conf": q.get("c"), "sig_q_tier": q.get("t"),
                            "sig_q_pillars": "/".join(str(x) for x in q.get("p") or []), "sig_q_side": best.get("side"),
                            "sig_q_secs_ago": round(ts - (best.get("at") or ts), 1)})
        except Exception as e:
            log.warning("Owner brain: signal quality %s: %s", sym, e)
        return out

    def _in_trade(self, pos, ts, quote, m1, b1, close_ts):
        side = pos.get("side") or "long"
        avg, qty, stop = pos.get("avg"), pos.get("qty") or 0, pos.get("stop")
        px = (quote.get("bid") if side == "long" else quote.get("ask")) or (dv.upto(b1, close_ts) or [[None] * 5])[-1][4]
        sgn = 1 if side == "long" else -1
        t0 = pos.get("entry_ts") or ts
        mine, other = ("floor", "ceiling") if side == "long" else ("ceiling", "floor")
        since = [m for m in m1 if m["close"] > t0]
        return {"time_in_trade_sec": round(ts - t0, 1), "adds_so_far": pos.get("adds"),
                "unrealized_pnl_usd": round((px - avg) * qty * sgn, 2) if px and avg else None,
                "unrealized_pnl_pct": round((px - avg) / avg * 100 * sgn, 4) if px and avg else None,
                "dist_to_stop_pct": round(abs(px - stop) / px * 100, 4) if px and stop else None,
                "new_floor_formed_since_entry": _b(any(m["side"] == mine for m in since)),
                "ceiling_fired_since_entry": _b(any(m["side"] == other for m in since))}

    # ---------- the loop's look (the radar's loop, every 2 s) ----------
    def tick(self, now=None):
        try:
            self._tick(now or self.clock())
        except Exception as e:
            log.warning("Owner brain: tick: %s", e)

    def _tick(self, now):
        if rd.session_state(now, False) == "open":
            self._holds(now)
            self._ignored(now)
        self._stops(now)
        if now - self._grade_at > 60:  # (on the brain's thread: a floor's 30 minutes is a detect of its own, never the loop's)
            self._grade_at = now
            self._put({"grade": now})

    def _open(self):
        out = {}
        semi = self._semi()
        for sym, p in ((semi._sim() if semi is not None else {}) or {}).items():
            if p.get("qty"):
                out[f"sim:{sym}:{int(p.get('entry_ts') or 0)}"] = (sym, self.position(sym))
        T = self._trade()
        for r in (T._rows("WHERE status IN ('sending', 'open')") if T is not None else []):
            out[f"live:{r['id']}"] = (r["sym"], self._row_pos(r))
        return out

    def _holds(self, now):
        opn = self._open()
        for ref in [r for r in self._hold_at if r not in opn]:  # (closed: let go)
            self._hold_at.pop(ref, None)
        for ref in [r for r in self._closing if r.startswith("sim:") and r not in opn]:
            self._closing.discard(ref)
        for ref, (sym, pos) in opn.items():
            if pos is None:
                continue
            last = self._hold_at.setdefault(ref, now)  # (the first a full 3 minutes after it is first seen)
            if now - last >= HOLD_EVERY:
                self._hold_at[ref] = now
                self.record("HOLD_TICK", sym, now, pos=pos)

    def _ignored(self, now):
        semi = self._semi()
        R = self.radar
        if semi is None or R is None:
            return
        S = semi.settings()
        armed = set(semi.armed or {})
        opn = self._open()
        for key, book in list((getattr(R, "_locked", {}) or {}).items()):
            sym, tf, preset = key[0], key[1], key[2]
            if tf not in ("1m", "5m") or preset != S.get("preset") or sym in armed:
                continue
            for (ts, side), s in list(book.get("sigs", {}).items()):
                k = (sym, int(ts), side)
                at = s.get("at") or 0
                if k in self._ign_done or not 0 <= now - at <= 5 * 60:
                    self._ign.pop(k, None)  # (seen near the close and never decided: let go)
                    continue
                if k not in self._ign:
                    self._ign[k] = {"at": at, "quote": self._quote(sym, now), "tf": tf}
                if now - at >= IGNORE_AFTER:
                    self._ign_done[k] = None
                    w = self._ign.pop(k)
                    held = any(x[0] == sym and (x[1] or {}).get("entry_ts") and (x[1]["entry_ts"] >= at - 1)
                               for x in opn.values())
                    taken = (sym, int(ts), side) in {tuple(x) for x in getattr(semi, "taken", [])}
                    if not held and not taken:  # (its time the mark's lock; its quote the one seen then)
                        self._put({"event_type": "IGNORED_SIGNAL", "sym": sym, "ts": w["at"], "quote": w["quote"],
                                   "ctx": {"sig_side": side, "sig_tf": w["tf"], "trigger_tf": S.get("tf"),
                                           "preset": S.get("preset")}, "pos": None})
        if len(self._ign_done) > 5000:  # (the oldest let go: long past their 5 minutes)
            self._ign_done = dict.fromkeys(list(self._ign_done)[-2000:])

    def _stops(self, now):
        """A radar trade that closed with no close of the owner's or the ceiling's: its stop (AUTO_EXIT_STOP), at its
        close's time."""
        T = self._trade()
        if T is None:
            return
        rows = {r["id"]: r for r in T._rows("WHERE status IN ('sending', 'open')")}
        for tid, r in list(self._live.items()):
            if tid in rows:
                continue
            self._live.pop(tid)
            ref = f"live:{tid}"
            if ref in self._closing:
                self._closing.discard(ref)
                continue
            got = T._rows("WHERE id = ?", (tid,))
            done = got[0] if got else r
            # (only IBKR's stop is a stop-out: a take-profit's fill or a close outside the radar is none; their
            #  exit reason is on the entry's outcome, exit_kind())
            if done.get("status") == "closed" and done.get("closed") and self.exit_kind(done) == "stop":
                self.record("AUTO_EXIT_STOP", r["sym"], done["closed"], pos=self._row_pos(r),
                            exit_reason=(done.get("note") or "stop")[:40])
        self._live.update(rows)

    @staticmethod
    def exit_kind(r):
        """How a radar trade ended, by its last exit fill: "stop", "tp", "close" (a close order), "outside"."""
        if r.get("status") == "closed_outside":
            return "outside"
        fills = [e for e in (r.get("events") or []) if isinstance(e, dict) and e.get("kind") == "fill"
                 and e.get("of") not in ("entry", "add")]
        of = str(fills[-1].get("of") or "") if fills else ""
        return "tp" if of == "tp" else "close" if of.startswith("close") else "stop"

    # ---------- the outcomes (background) ----------
    def grade(self, now, limit=400):
        if not self._x:
            return
        rows = self._r("SELECT id, ts, event_type, sym, trade_ref, row, outcome FROM owner_brain WHERE graded = 0 "
                       "AND ts < ? ORDER BY id LIMIT ?", (now - 60, limit))
        bars = {}
        for i, ts, et, sym, ref, row, out in rows:
            try:
                o = json.loads(out or "{}")
                was = dict(o)
                b1 = bars.get(sym)
                if b1 is None:
                    b1 = bars[sym] = self._bars(sym)
                done = self._grade(et, sym, ts, ref, json.loads(row or "{}"), o, b1, now)
                if done or o != was:  # (nothing new: nothing written)
                    self._x("UPDATE owner_brain SET outcome = ?, graded = ? WHERE id = ?", (json.dumps(o), 1 if done else 0, i))
            except Exception as e:
                log.warning("Owner brain: grade %s: %s", i, e)
                if self._over(ts, now):  # (a row that cannot be graded never re-read for ever)
                    self._x("UPDATE owner_brain SET graded = 1 WHERE id = ?", (i,))

    @staticmethod
    def _over(ts, now):
        """The event's session is over and its last bar is in (or the event is two days old): nothing more will come."""
        if now - ts > 2 * 86400:
            return True
        d = rd.ny(ts)
        end = d.replace(hour=16, minute=0, second=0, microsecond=0).timestamp()
        return ts < end and now > end + 180

    def _grade(self, et, sym, ts, ref, row, o, b1, now):
        """Fills o; True when nothing is left to wait for (or the event is two days old)."""
        old = self._over(ts, now)  # (a window past 16:00 is cut at the close: its missing bars never come)
        sgn = -1 if row.get("direction") == "SHORT" else 1
        if et in FORWARD:
            S = self._settings()
            o["fwd_15m_pct"] = o.get("fwd_15m_pct") if o.get("fwd_15m_pct") is not None else forward_of(b1, ts, 15)
            o["fwd_30m_pct"] = o.get("fwd_30m_pct") if o.get("fwd_30m_pct") is not None else forward_of(b1, ts, 30)
            if o.get("floor_win_30m") is None:
                o["floor_win_30m"] = floor_win(b1, ts, S.get("preset", "balanced"), S.get("spring", True))
            return old or all(o.get(k) is not None for k in ("fwd_15m_pct", "fwd_30m_pct", "floor_win_30m"))
        if et in EXITS:
            t0 = int(ts) // 60 * 60
            by = {b[0]: b for b in b1}
            base = by.get(t0 - 60)
            for n in (5, 15, 30):
                k = f"markout_{n}m_pct"
                z = by.get(t0 - 60 + n * 60)
                if o.get(k) is None and base and z and _pct(z[4], base[4]) is not None:
                    o[k] = round(_pct(z[4], base[4]) * sgn, 4)
            return old or all(o.get(f"markout_{n}m_pct") is not None for n in (5, 15, 30))
        if et in ENTRIES and ref:
            res = self._result(ref, sym, ts)
            if res is None:
                return old
            o.update({k: v for k, v in res.items() if k in OUTS})
            t1 = res.get("closed") or ts
            span = [b for b in b1 if ts - 60 <= b[0] < t1]
            avg = res.get("avg")
            if span and avg:
                hi, lo = max(b[2] for b in span), min(b[3] for b in span)
                o["mfe_pct"] = round(((hi if sgn > 0 else lo) - avg) / avg * 100 * sgn, 4)
                o["mae_pct"] = round(((lo if sgn > 0 else hi) - avg) / avg * 100 * sgn, 4)
            return True
        return True

    def _result(self, ref, sym, ts):
        """A closed trade's result: {"pnl_usd", "pnl_pct", "win", "exit_reason", "hold_sec", "avg", "closed"}, or None
        while it is open."""
        if ref.startswith("live:"):
            T = self._trade()
            got = T._rows("WHERE id = ?", (int(ref.split(":")[1]),)) if T is not None else []
            r = got[0] if got else None
            if not r or r.get("status") in ("sending", "open") or r.get("pnl") is None:
                return None if not r or r.get("status") in ("sending", "open") else {}
            cost = float(r.get("avg") or 0) * float(r.get("entry_qty") or r.get("exit_qty") or 0)
            ex = self._r("SELECT row FROM owner_brain WHERE trade_ref = ? AND event_type IN (?, ?, ?) ORDER BY id DESC LIMIT 1",
                         (ref,) + EXITS) if self._x else []
            kind = self.exit_kind(r)
            reason = ((json.loads(ex[0][0]).get("event_type") if ex else None)
                      or {"tp": "TP", "outside": "CLOSED_OUTSIDE", "close": "CLOSE"}.get(kind) or "AUTO_EXIT_STOP")
            return {"pnl_usd": r["pnl"], "pnl_pct": round(r["pnl"] / cost * 100, 4) if cost else None,
                    "win": 1 if r["pnl"] > 0 else 0, "exit_reason": reason, "hold_sec": round((r["closed"] or ts) - r["opened"], 1),
                    "avg": r.get("avg"), "closed": r.get("closed")}
        semi = self._semi()
        if semi is None:
            return {}
        t0 = float(ref.split(":")[2])
        for x in semi.ledger(5000):
            try:
                xts = float(x.get("ts") or 0)
            except ValueError:
                continue
            if x.get("mode") == "SIM" and x.get("sym") == sym and x.get("event") == "exit" and xts >= t0 - 1:
                pnl, avg, qty = float(x.get("pnl") or 0), float(x.get("avg") or 0), float(x.get("qty") or 0)
                return {"pnl_usd": pnl, "pnl_pct": round(pnl / (avg * qty) * 100, 4) if avg and qty else None,
                        "win": 1 if pnl > 0 else 0, "exit_reason": x.get("exit_reason"), "hold_sec": round(xts - t0, 1),
                        "avg": avg, "closed": xts}
        return None if sym in (semi._sim() or {}) else {}

    # ---------- the export ----------
    def rows(self, since=0, limit=200000):
        """Every event since `since`, flattened as the export's CSV has it (COLUMNS)."""
        if not self._x:
            return []
        out = []
        for i, row, feats, outcome in self._r("SELECT id, row, feats, outcome FROM owner_brain WHERE ts >= ? ORDER BY id LIMIT ?",
                                               (since, limit)):
            r = json.loads(row or "{}")
            r["id"] = i
            r.update({"f_" + k: v for k, v in json.loads(feats or "{}").items()})
            r.update({"o_" + k: v for k, v in json.loads(outcome or "{}").items() if k in OUTS})
            out.append({k: r.get(k) for k in COLUMNS})
        return out

    def export(self, now=None):
        """(name, zip bytes): owner_brain_events.csv and the schema."""
        now = now or self.clock()
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=COLUMNS)
        w.writeheader()
        for r in self.rows():
            w.writerow({k: ("" if v is None else v) for k, v in r.items()})
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("owner_brain_events.csv", buf.getvalue())
            try:
                doc = os.path.join(os.path.dirname(os.path.abspath(__file__)), "owner_brain_schema.md")  # (the image has polybot/ only)
                with open(doc, encoding="utf-8") as fh:
                    zf.writestr("SCHEMA.md", fh.read())
            except Exception:
                pass
        return f"owner-brain-{rd.ny(now).strftime('%Y%m%d')}.zip", z.getvalue()

    def summary(self):
        if not self._x:
            return {}
        got = self._r("SELECT event_type, COUNT(*) FROM owner_brain GROUP BY event_type")
        days = self._r("SELECT COUNT(DISTINCT day) FROM owner_brain")
        return {"events": {k: n for k, n in got}, "days": days[0][0] if days else 0, "queued": self.q.qsize()}
