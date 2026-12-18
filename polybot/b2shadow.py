"""1.591, the owner's yes (16.12.2026: "כן, תבנה את כרטיס הצל של B2 אחרי 18.12"), in the form the team approved
(BUILD-REDUCED, a statistician and a chaos reviewer): the Atlas Quant Discovery's B2 (30-minute noise area + VWAP
momentum, Zarattini/Aziz/Barbon 2024) on MNQ, in the SHADOW. Never an order: nothing here can place, change or cancel
one. It reads only the radar's black box's own data (discovery.py: MNQ's and QQQ's regular-session 1-minute bars,
built from IBKR's 5-second bars on its read-only connection, and MNQ's live quote) and, while fewer than 14 sessions
are kept, IBKR's 30-minute history of the same contract on that same connection (once in 30 minutes at most).

What it can settle in 60-90 sessions (the team: about 33-49 would-be trades, far too few for the edge itself, which
needs about 400 sessions): the execution (the real cost of each would-be trade at IBKR's bid/ask, against the
backtest's 0.75 point) and the parity (the same engine on QQQ's bars, the backtest's own instrument, deciding the same
days and entries). The P&L only as a tripwire for gross breakage. The rules, set before the data: RULES below.

The engine (b2_session) is the research's b2_run (results/quant_discovery, branch claude/atlas-research) for one
session, line for line: k = 1.0, re-entry, skip choppy days (the prior session's 1-minute realized vol < 10% or |open
gap| < 0.15%), sigma over the 14 prior sessions (at least 11 values a checkpoint), decisions on the closes of
10:00..15:30 New York, the backtest's fill the open of the minute after, flat at 15:58 (12:58 on an early close)."""
import bisect
import datetime as dt
import json
import logging
import math
import time

log = logging.getLogger("polybot")

CFG = {"k": 1.0, "reentry": True, "lookback": 14, "rv_thr": 0.10, "gap_thr": 0.0015}
CHECKPOINTS = list(range(30, 361, 30))  # minutes after 9:30 (10:00 .. 15:30)
FLAT_OFF = 1  # (the research's 389 - 15:58's slot: flat = end - 1 - FLAT_OFF, 15:58 or 12:58)
OPEN_M = 570
MULT = 2.0  # MNQ $/point
FEES_RT = 1.24  # commissions + exchange/NFA a round trip (the research's)
BT_COST_RT = 2.74  # the research's whole round trip: fees + 0.50 pt spread + 0.25 pt slippage
ASSUMED_PTS = 0.75
INSTS = ("MNQ", "QQQ")  # MNQ: the card; QQQ: the backtest's own instrument, for the parity
LATE = 20.0  # seconds after a decision's moment: later (a start in the middle of a session) no live fill is taken
HIST_EVERY = 1800
NEAR_GAP, NEAR_RV = 0.0005, 0.01  # a day this near a chop threshold on either engine: out of the day agreement
BIG_GAP = 0.01

RULES = {
    "check_at": 60, "verdict_at": 90,
    "exec_pass_pts": 1.5, "exec_drop_pts": 3.0, "exec_min_trades": 20,
    "day_agree_go": 0.95, "entry_match_go": 0.85, "entry_match_drop": 0.75, "parity_min_entries": 20,
    "pnl_trip_60": -1208.0, "pnl_trip_90": -788.0,
    "text": ("נקבע מראש (16.12.2026, הצוות: סטטיסטיקאי + חוקר כאוס, BUILD-REDUCED). הכרטיס בודק ביצוע והתאמה, לא את "
             "היתרון עצמו (לזה צריך כ-400 סשנים). ביצוע: עלות אמיתית ממוצעת לסיבוב (מחיר ההחלטה מול bid/ask של "
             "אינטראקטיב) עד 1.5 נקודות עובר, מעל 3 נפסל, ביניהם ממשיכים לאסוף (לפחות 20 עסקאות עם שני צדדים חיים). "
             "התאמה (אותו מנוע על QQQ): הסכמה על ימי מסחר/דילוג 95% ומעלה, וכניסות תואמות (אותו יום, אותו צד, עד "
             "נקודת בדיקה אחת) 85% ומעלה עובר, מתחת ל-75% נפסל (לפחות 20 כניסות). P&L רק כמלכודת לשבר גס: מצטבר "
             "מתחת ל-1,208$- ב-60 סשנים או מתחת ל-788$- ב-90 נפסל. בדיקה ב-60 סשנים (כישלון עוצר מוקדם), פסיקה ב-90. "
             "GO פירושו: הביצוע אושר, היתרון עדיין נשען על הבקטסט; הצעד הבא בדיקת נייר, לא כסף אמיתי."),
}

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS b2s_days (inst TEXT, day TEXT, con TEXT, open REAL, close REAL, x TEXT, rv REAL,
    hi REAL, lo REAL, src TEXT, PRIMARY KEY (inst, day))""",
    """CREATE TABLE IF NOT EXISTS b2s_sessions (inst TEXT, day TEXT, closed INTEGER, eligible INTEGER, why TEXT,
    data TEXT, PRIMARY KEY (inst, day))""",
    """CREATE TABLE IF NOT EXISTS b2s_trades (id TEXT PRIMARY KEY, day TEXT, side INTEGER, es INTEGER, xs INTEGER,
    reason TEXT, status TEXT, data TEXT)""",
)


# ---------- the engine (pure: the research's build_grid / prepare / sigma / b2_run, one session) ----------
def grid(bars, end):
    """A session's 1-minute bars [(slot, (ts, o, h, l, c, v))] onto its slots so far: a missing minute a flat bar at
    the previous close (volume 0; before the first, at its open). VWAP of (H+L+C)/3, the running mean while no volume.
    None when there is no bar."""
    by = {s: b for s, b in bars if 0 <= s < end}
    if not by:
        return None
    upto = max(by)
    prev = by[min(by)][1]
    O, H, L, C, V = [], [], [], [], []
    for s in range(upto + 1):
        b = by.get(s)
        if b is None:
            O.append(prev), H.append(prev), L.append(prev), C.append(prev), V.append(0.0)
        else:
            O.append(b[1]), H.append(b[2]), L.append(b[3]), C.append(b[4]), V.append(float(b[5] or 0))
            prev = b[4]
    vw, cv, cpv, ctp = [], 0.0, 0.0, 0.0
    for i in range(len(C)):
        tp = (H[i] + L[i] + C[i]) / 3.0
        cv += V[i]
        cpv += tp * V[i]
        ctp += tp
        vw.append(cpv / cv if cv > 0 else ctp / (i + 1))
    return {"O": O, "H": H, "L": L, "C": C, "V": V, "vwap": vw, "n": len(by), "upto": upto, "first": min(by)}


def day_stats(g, end):
    """A whole session's open, close, |C[m-1]/O[0] - 1| at each checkpoint (None past its close), the realized vol
    (annualized, the first minute's open-to-close and every close-to-close log return), high and low. None unless
    whole (the research drops < 80% of its minutes)."""
    if g is None or g["first"] != 0 or g["n"] < 0.8 * end or g["upto"] < end - 1:
        return None
    C, O = g["C"], g["O"]
    r2 = math.log(C[0] / O[0]) ** 2 + sum(math.log(C[i] / C[i - 1]) ** 2 for i in range(1, end))
    return {"open": O[0], "close": C[end - 1], "x": [abs(C[m - 1] / O[0] - 1.0) if m <= end else None for m in CHECKPOINTS],
            "rv": math.sqrt(252.0 * r2), "hi": max(g["H"][:end]), "lo": min(g["L"][:end])}


def half_hour_stats(bars, end):
    """The same from 30-minute bars [(slot, o, h, l, c, ...)] (the bar starting at m-30 closes at the minute m-1's
    close): no realized vol (the 1-minute history has the prior session's). None unless every half hour is there."""
    by = {b[0]: b[1:5] for b in bars}
    need = list(range(0, end, 30))
    if any(s not in by for s in need):
        return None
    o = by[0][0]
    return {"open": o, "close": by[end - 30][3], "rv": None,
            "x": [abs(by[m - 30][3] / o - 1.0) if m <= end else None for m in CHECKPOINTS],
            "hi": max(by[s][1] for s in need), "lo": min(by[s][2] for s in need)}


def sigma(prior):
    """sigma at each checkpoint from the 14 sessions before (oldest first, each its x): the mean of the values
    there, with at least 11; None while fewer than 14 sessions."""
    lb = CFG["lookback"]
    if len(prior) < lb:
        return None
    out = []
    for j in range(len(CHECKPOINTS)):
        v = [x[j] for x in prior[-lb:] if x[j] is not None]
        out.append(sum(v) / len(v) if len(v) >= max(1, lb - 3) else None)
    return out


def chop(rvp, gap):
    """skip_chop: traded only with the prior session's realized vol >= 10% and |open gap| >= 0.15%."""
    return not (rvp is not None and rvp >= CFG["rv_thr"] and gap is not None and abs(gap) >= CFG["gap_thr"])


def near(rvp, gap):
    return (gap is not None and abs(abs(gap) - CFG["gap_thr"]) <= NEAR_GAP) or \
        (rvp is not None and abs(rvp - CFG["rv_thr"]) <= NEAR_RV)


def b2_session(g, pc, sg, end):
    """b2_run for one session on the slots known so far: the decisions [(m, act, side, why, px, upper, lower, vwap)]
    (act "enter" / "exit"; px the close of the minute m-1, the backtest's fill O[m]), the position after them, the
    flat slot. A checkpoint is decided only once the minute m-1 is closed."""
    k = CFG["k"]
    flat = end - 1 - FLAT_OFF
    out, pos, ul, us = [], 0, False, False
    for j, m in enumerate(CHECKPOINTS):
        if m >= flat or g["upto"] < m - 1:
            break
        if sg is None or sg[j] is None:
            continue
        u = max(g["O"][0], pc) * (1.0 + k * sg[j])
        lw = min(g["O"][0], pc) * (1.0 - k * sg[j])
        px, vw = g["C"][m - 1], g["vwap"][m - 1]
        exited = 0
        if pos == 1 and px < max(u, vw):
            out.append((m, "exit", 1, "trail", px, u, lw, vw))
            pos, exited = 0, 1
        elif pos == -1 and px > min(lw, vw):
            out.append((m, "exit", -1, "trail", px, u, lw, vw))
            pos, exited = 0, -1
        if pos == 0:
            if px > u and (CFG["reentry"] or not ul) and exited != 1:
                pos, ul = 1, True
                out.append((m, "enter", 1, "upper", px, u, lw, vw))
            elif px < lw and (CFG["reentry"] or not us) and exited != -1:
                pos, us = -1, True
                out.append((m, "enter", -1, "lower", px, u, lw, vw))
    return out, pos, flat


def pair(decided):
    """The decisions (dicts, any order) as trades [(entry, exit)], an open one as (entry, None)."""
    out, cur = [], None
    for d0 in sorted(decided, key=lambda d0: (d0["slot"], d0["act"] == "enter")):
        if d0["act"] == "enter":
            cur = d0
        elif cur is not None:
            out.append((cur, d0))
            cur = None
    if cur is not None:
        out.append((cur, None))
    return out


def trade_of(day, e, x):
    """A would-be trade: the backtest's P&L (its fills, its cost), the live one (IBKR's ask to buy, bid to sell, at
    the decision, fees only), and the real cost in points against the decision's price (the backtest assumes 0.75)."""
    side = e["side"]
    t = {"id": f"MNQ:{day}:{e['slot']}", "day": day, "side": side, "es": e["slot"], "xs": x["slot"] if x else None,
         "reason": x["why"] if x else None, "sig_e": e.get("px"), "sig_x": x.get("px") if x else None,
         "bt_e": e.get("bt"), "bt_x": x.get("bt") if x else None, "live_e": e.get("live"),
         "live_x": x.get("live") if x else None, "spread_e": e.get("spread"), "spread_x": x.get("spread") if x else None}
    if t["bt_e"] is not None and t["bt_x"] is not None:
        t["pnl_bt"] = round(side * (t["bt_x"] - t["bt_e"]) * MULT - BT_COST_RT, 2)
    if t["live_e"] is not None and t["live_x"] is not None:
        t["pnl_live"] = round(side * (t["live_x"] - t["live_e"]) * MULT - FEES_RT, 2)
        if t["sig_e"] is not None and t["sig_x"] is not None:
            t["cost_pts"] = round(side * (t["live_e"] - t["sig_e"]) + side * (t["sig_x"] - t["live_x"]), 2)
        if t["bt_e"] is not None and t["bt_x"] is not None:
            t["slip_vs_bt"] = round(side * (t["live_e"] - t["bt_e"]) + side * (t["bt_x"] - t["live_x"]), 2)
    t["status"] = "open" if x is None else ("done" if "pnl_bt" in t else "waiting")
    return t


def parity(sessions):
    """MNQ's decisions against QQQ's on the days both were closed: the days traded or skipped alike (days near a
    chop threshold on either engine left out: QQQ's dividend, the open auction), and the entries matched (the same
    side within one checkpoint on the other), over every entry of either."""
    by = {}
    for s in sessions:
        if s.get("closed"):
            by.setdefault(s["day"], {})[s["inst"]] = s
    agree = days = near_days = big = big_agree = matched = entries = 0
    for two in by.values():
        if len(two) < 2:
            continue
        a, b = two["MNQ"], two["QQQ"]
        ta = [(d0[0], d0[2]) for d0 in a.get("decisions") or [] if d0[1] == "enter"]
        tb = [(d0[0], d0[2]) for d0 in b.get("decisions") or [] if d0[1] == "enter"]
        if near(a.get("rvp"), a.get("gap")) or near(b.get("rvp"), b.get("gap")):
            near_days += 1
        else:
            days += 1
            agree += bool(ta) == bool(tb)
            if abs(a.get("gap") or 0) >= BIG_GAP:
                big += 1
                big_agree += bool(ta) == bool(tb)
        for mine, other in ((ta, tb), (tb, ta)):
            for m, side in mine:
                entries += 1
                matched += any(s2 == side and abs(m2 - m) <= 30 for m2, s2 in other)
    return {"days": days, "day_agree": round(agree / days, 3) if days else None, "near_days": near_days,
            "big_gap_days": big, "big_gap_agree": round(big_agree / big, 3) if big else None,
            "entries": entries, "entry_match": round(matched / entries, 3) if entries else None}


def verdict(sessions, trades):
    """The rules set before the data (RULES): the execution and the parity decide, the P&L only trips."""
    R = RULES
    mnq = sorted((s for s in sessions if s["inst"] == "MNQ" and s.get("closed")), key=lambda s: s["day"])
    n = len(mnq)
    done = [t for t in trades if t.get("status") == "done"]
    live = [t for t in done if t.get("cost_pts") is not None]
    cost = sum(t["cost_pts"] for t in live) / len(live) if live else None
    slip = [t["slip_vs_bt"] for t in live if t.get("slip_vs_bt") is not None]
    P = parity(sessions)

    def cum_to(k):
        if n < k:
            return None
        last = mnq[k - 1]["day"]
        return round(sum(t.get("pnl_live", t.get("pnl_bt", 0.0)) for t in done if t["day"] <= last), 2)

    c60, c90 = cum_to(R["check_at"]), cum_to(R["verdict_at"])
    out = {"sessions": n, "eligible": sum(1 for s in mnq if s.get("eligible")), "trades": len(done),
           "live_trades": len(live), "cost_pts": round(cost, 3) if cost is not None else None,
           "slip_vs_bt": round(sum(slip) / len(slip), 3) if slip else None, "parity": P,
           "pnl_bt": round(sum(t.get("pnl_bt", 0.0) for t in done), 2),
           "pnl_live": round(sum(t["pnl_live"] for t in live), 2) if live else None,
           "cum_60": c60, "cum_90": c90, "rules": R, "why": []}
    exec_ok = len(live) >= R["exec_min_trades"]
    par_ok = (P["entries"] or 0) >= R["parity_min_entries"]
    drop = []
    if n >= R["check_at"]:
        if exec_ok and cost > R["exec_drop_pts"]:
            drop.append(f"execution: {cost:.2f} pt > {R['exec_drop_pts']}")
        if par_ok and P["entry_match"] < R["entry_match_drop"]:
            drop.append(f"parity: entries {P['entry_match']:.0%} < {R['entry_match_drop']:.0%}")
        if c60 is not None and c60 < R["pnl_trip_60"]:
            drop.append(f"P&L tripwire: {c60:.0f} at 60 < {R['pnl_trip_60']:.0f}")
    if n >= R["verdict_at"] and c90 is not None and c90 < R["pnl_trip_90"]:
        drop.append(f"P&L tripwire: {c90:.0f} at 90 < {R['pnl_trip_90']:.0f}")
    if drop:
        out.update(verdict="DROP", why=drop)
    elif n < R["verdict_at"]:
        out["verdict"] = "collecting"
    else:
        need = []
        if not exec_ok:
            need.append(f"execution: {len(live)} of {R['exec_min_trades']} trades")
        elif cost > R["exec_pass_pts"]:
            need.append(f"execution: {cost:.2f} pt > {R['exec_pass_pts']}")
        if not par_ok:
            need.append(f"parity: {P['entries']} of {R['parity_min_entries']} entries")
        else:
            if P["entry_match"] < R["entry_match_go"]:
                need.append(f"parity: entries {P['entry_match']:.0%} < {R['entry_match_go']:.0%}")
            if P["day_agree"] is None or P["day_agree"] < R["day_agree_go"]:
                need.append(f"parity: days {P['day_agree']} < {R['day_agree_go']}")
        out.update(verdict="GO" if not need else "extend", why=need)
    return out


# ---------- the card (driven from the black box's own loop, under its lock: no thread, no connection of its own) ----
class B2Shadow:
    def __init__(self, disc):
        self.d = disc
        self._x = disc._x
        self.error = None
        self.days = {i: {} for i in INSTS}  # inst -> {day: stats with con, src}
        self.sess = {}  # (inst, day) -> the session's state (decided: {"m:act": decision})
        self.trades = {}
        self._hist_at, self._hist_day, self._fb_key, self._con, self._gkey, self._saved = {}, {}, {}, {}, {}, {}
        self._cache = (0.0, None)
        if self._x:
            for q in SCHEMA:
                self._x(q)
            for i, day, con, o, c, x, rv, hi, lo, src in self._x(
                    "SELECT inst, day, con, open, close, x, rv, hi, lo, src FROM b2s_days"):
                if i in self.days:
                    self.days[i][day] = {"con": con, "open": o, "close": c, "x": json.loads(x), "rv": rv, "hi": hi,
                                         "lo": lo, "src": src}
            for i, day, data in self._x("SELECT inst, day, data FROM b2s_sessions WHERE closed = 0"):
                self.sess[(i, day)] = json.loads(data)
            for (data,) in self._x("SELECT data FROM b2s_trades"):
                t = json.loads(data)
                self.trades[t["id"]] = t

    # ---- time ----
    @staticmethod
    def _day(ts):
        from .discovery import et
        return et(ts).strftime("%Y-%m-%d")

    @staticmethod
    def _end(ts):
        from .discovery import close_m
        return close_m(ts) - OPEN_M

    @staticmethod
    def _slot(ts):
        from .discovery import minute_et
        return minute_et(ts) - OPEN_M

    @staticmethod
    def _at(ts, slot):
        from .discovery import et
        m = OPEN_M + slot
        return et(ts).replace(hour=m // 60, minute=m % 60, second=0, microsecond=0).timestamp()

    def _con_of(self, inst):
        return (self.d.local or {}).get(inst) or inst

    # ---- the sessions kept ----
    def _keep_day(self, inst, day, st, src, con):
        old = self.days[inst].get(day)
        if old and old.get("con") == con and (old.get("src") == "1m" or src != "1m"):
            return
        st = dict(st, src=src, con=con)
        self.days[inst][day] = st
        if self._x:
            self._x("INSERT OR REPLACE INTO b2s_days (inst, day, con, open, close, x, rv, hi, lo, src) VALUES "
                    "(?,?,?,?,?,?,?,?,?,?)", (inst, day, con, st["open"], st["close"], json.dumps(st["x"]), st.get("rv"),
                                              st.get("hi"), st.get("lo"), src))

    def _from_bars(self, inst, today, now):
        """Every whole session before today in the black box's 1-minute bars (five), kept with its contract (looked
        at again only when those bars change: a start's history, a roll, a new day)."""
        from .discovery import trading_day
        con = self._con_of(inst)
        b1 = self.d.b1.get(inst) or []
        n = bisect.bisect_left(b1, (self._at(now, 0),))
        key = (con, today, b1[0][0] if b1 else None, n)
        if self._fb_key.get(inst) == key:
            return
        self._fb_key[inst] = key
        by = {}
        for b in b1[:n]:
            dd = self._day(b[0])
            if dd < today and trading_day(b[0]):
                by.setdefault(dd, []).append((self._slot(b[0]), b))
        for dd, bs in by.items():
            end = self._end(bs[0][1][0])
            st = day_stats(grid(bs, end), end)
            if st:
                self._keep_day(inst, dd, st, "1m", con)

    def _history(self, inst, gw, now, today):
        """IBKR's 30-minute bars of the contract followed, a month (once in HIST_EVERY at most), while fewer than 14
        sessions of it are kept before today."""
        from .discovery import trading_day
        con = self._con_of(inst)
        if sum(1 for dd, s in self.days[inst].items() if dd < today and s.get("con") == con) >= CFG["lookback"]:
            return
        if gw is None or now - self._hist_at.get(inst, 0) < HIST_EVERY or self._hist_day.get(inst) == (today, con):
            return
        if any(-120 <= now - self._at(now, m) <= 60 for m in CHECKPOINTS + [self._end(now) - 1 - FLAT_OFF]):
            return  # (never a history's wait in the minutes around a decision)
        self._hist_at[inst] = now
        try:
            bars = gw.disc_history(inst, "1 M", "30 mins")
        except Exception as e:
            self.error = f"IBKR 30-minute history {inst}: {type(e).__name__}: {e}"[:200]
            log.warning("B2 shadow: %s", self.error)
            return
        self._hist_day[inst] = (today, con)  # (read once a day: what it lacks the sessions recorded here fill)
        by = {}
        for ts, o, h, l, c, *_ in bars or []:
            dd = self._day(ts)
            if dd < today and trading_day(ts):
                by.setdefault(dd, []).append((self._slot(ts), o, h, l, c, ts))
        for dd, bs in by.items():
            st = half_hour_stats(bs, self._end(bs[0][5]))
            if st:
                self._keep_day(inst, dd, st, "30m", con)

    # ---- each look ----
    def tick(self, now, gw=None):
        from .discovery import trading_day
        if not trading_day(now):
            return
        today, end = self._day(now), self._end(now)
        for inst in INSTS:
            con = self._con_of(inst)
            if self._con.get(inst) not in (None, con):
                self._hist_at[inst] = 0  # (a roll: the new contract's own sessions, its history read anew)
            self._con[inst] = con
            self._from_bars(inst, today, now)
            self._history(inst, gw, now, today)
            self._session(inst, today, end, now)
        if self._slot(now) >= end + 2:  # (two minutes after the close: the day kept and closed)
            for inst in INSTS:
                self._close_day(inst, today, end, now)

    def _today_grid(self, inst, now, end):
        """Today's minutes (the black box's are oldest first), slotted from today's 9:30."""
        b1 = self.d.b1.get(inst) or []
        t0 = self._at(now, 0)
        bars = [(int(b[0] - t0) // 60, b) for b in b1[bisect.bisect_left(b1, (t0,)):] if b[0] < t0 + 86400 / 2]
        return grid(bars, end)

    def _session(self, inst, today, end, now):
        S = self.sess.setdefault((inst, today), {"decided": {}, "spreads": {}})
        if S.get("closed"):
            return
        b1 = self.d.b1.get(inst) or []
        key = (len(b1), b1[-1][0] if b1 else None, len(self.days[inst]), self._con_of(inst))
        q = (self.d.quote or {}).get(inst) if inst == "MNQ" else None
        changed = self._spreads(S, now, end, q) if inst == "MNQ" else False
        if self._gkey.get(inst) == key and not self._flat_due(S, now):
            if changed:
                self._save_session(inst, today, S)
            return
        self._gkey[inst] = key
        g = self._today_grid(inst, now, end)
        if g is None or g["first"] != 0:
            return
        con = self._con_of(inst)
        prior = [self.days[inst][dd] for dd in sorted(self.days[inst]) if dd < today]
        last_day = max((dd for dd in self.days[inst] if dd < today), default=None)
        last = self.days[inst].get(last_day) if last_day else None
        ok = last is not None and (dt.date.fromisoformat(today) - dt.date.fromisoformat(last_day)).days <= 4
        pc = last["close"] if ok and last.get("con") == con else None
        gap = g["O"][0] / pc - 1.0 if pc else None
        rvp = last.get("rv") if ok else None
        sg = sigma([p["x"] for p in prior])
        S.update(pc=pc, gap=gap, rvp=rvp, open=g["O"][0], n_prior=len(prior), sigma=sg, con=con)
        if pc is None:
            why = "roll: the prior close is another contract's" if ok else "no prior session"
        elif sg is None:
            why = f"sigma: {len(prior)} of 14 sessions"
        elif chop(rvp, gap):
            why = "chop" if rvp is not None else "no prior realized vol"
        else:
            why = None
        S.update(eligible=why is None, why=why)
        if why:
            self._save_session(inst, today, S)
            return
        decisions, pos, flat = b2_session(g, pc, sg, end)
        S.update(pos=pos, flat=flat, next=self._next(g, pc, sg, flat))
        fl = [(flat, "flat", pos, "flat", g["C"][flat - 1] if g["upto"] >= flat - 1 else None, None, None, None)] \
            if pos and now >= self._at(now, flat) else []
        for m, act, side, why, px, u, lw, vw in decisions + fl:
            k = f"{m}:{act}"
            if k in S["decided"]:
                if S["decided"][k].get("px") is None and px is not None:
                    S["decided"][k]["px"] = px
                continue
            due = self._at(now, m)
            buy = (act == "enter") == (side == 1)
            live = None
            if inst == "MNQ" and now - due <= LATE and self._fresh(q, now):
                live = q["ask"] if buy else q["bid"]
            S["decided"][k] = {"slot": m, "act": act, "side": side, "why": why, "px": px, "upper": u, "lower": lw,
                               "vwap": vw, "at": now, "late": now - due > LATE, "live": live,
                               "spread": round(q["ask"] - q["bid"], 2) if live is not None else None}
        for d0 in S["decided"].values():  # (the backtest's fill: the open of the minute starting at the decision)
            if d0.get("bt") is None and d0["slot"] <= g["upto"]:
                d0["bt"] = g["O"][d0["slot"]]
        self._save_session(inst, today, S)
        if inst == "MNQ":
            for e, x in pair(S["decided"].values()):
                t = trade_of(today, e, x)
                if self.trades.get(t["id"]) != t:
                    self.trades[t["id"]] = t
                    if self._x:
                        self._x("INSERT OR REPLACE INTO b2s_trades (id, day, side, es, xs, reason, status, data) VALUES "
                                "(?,?,?,?,?,?,?,?)", (t["id"], today, t["side"], t["es"], t["xs"], t["reason"],
                                                       t["status"], json.dumps(t)))
                    self._cache = (0.0, None)

    @staticmethod
    def _fresh(q, now):
        from .discovery import fresh
        return fresh(q, now)

    def _flat_due(self, S, now):
        return bool(S.get("pos")) and S.get("flat") is not None and now >= self._at(now, S["flat"]) and \
            f"{S['flat']}:flat" not in S["decided"]

    def _spreads(self, S, now, end, q):
        """IBKR's spread at every checkpoint (and the flat), once, while fresh within LATE of it."""
        flat = end - 1 - FLAT_OFF
        for m in [c for c in CHECKPOINTS if c < flat] + [flat]:
            if str(m) in S["spreads"] or not (0 <= now - self._at(now, m) <= LATE) or not self._fresh(q, now):
                continue
            S["spreads"][str(m)] = round(q["ask"] - q["bid"], 2)
            return True
        return False

    @staticmethod
    def _next(g, pc, sg, flat):
        for j, m in enumerate(CHECKPOINTS):
            if m >= flat:
                return None
            if g["upto"] < m - 1 and sg[j] is not None:
                return {"slot": m, "upper": round(max(g["O"][0], pc) * (1 + CFG["k"] * sg[j]), 2),
                        "lower": round(min(g["O"][0], pc) * (1 - CFG["k"] * sg[j]), 2)}
        return None

    def _save_session(self, inst, day, S):
        body = json.dumps(S)
        if self._saved.get((inst, day)) == body:
            return
        self._saved[(inst, day)] = body
        if self._x:
            self._x("INSERT OR REPLACE INTO b2s_sessions (inst, day, closed, eligible, why, data) VALUES (?,?,?,?,?,?)",
                    (inst, day, 1 if S.get("closed") else 0, 1 if S.get("eligible") else 0, S.get("why"),
                     body))

    def _close_day(self, inst, today, end, now):
        S = self.sess.get((inst, today))
        if S is None or S.get("closed"):
            return
        st = day_stats(self._today_grid(inst, now, end), end)
        if st:
            self._keep_day(inst, today, st, "1m", self._con_of(inst))
        S.update(closed=True, whole=st is not None,
                 range=(st["hi"] - st["lo"]) / st["open"] if st else None,
                 decisions=[[d0["slot"], d0["act"], d0["side"]] for d0 in
                            sorted(S["decided"].values(), key=lambda d0: d0["slot"])])
        self._save_session(inst, today, S)
        self._cache = (0.0, None)

    # ---- what the page and the research read ----
    def sessions(self):
        if not self._x:
            return [dict(S, inst=i, day=d) for (i, d), S in self.sess.items()]
        return [dict(json.loads(data), inst=i, day=d) for i, d, data in self._x("SELECT inst, day, data FROM b2s_sessions")]

    def view(self, now=None):
        now = now or time.time()
        at, kept = self._cache
        if kept is not None and now - at < 30:
            return kept
        out = verdict(self.sessions(), list(self.trades.values()))
        S = self.sess.get(("MNQ", self._day(now))) or {}
        out.update(today={k: S.get(k) for k in ("eligible", "why", "pc", "open", "gap", "rvp", "pos", "next", "n_prior",
                                                "con")},
                   today_decisions=sorted(S.get("decided", {}).values(), key=lambda d0: d0["slot"]),
                   spreads_today=S.get("spreads", {}), days_kept={i: len(v) for i, v in self.days.items()},
                   error=self.error, recent=sorted(self.trades.values(), key=lambda t: (t["day"], t["es"]))[-12:])
        self._cache = (now, out)
        return out
