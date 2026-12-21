"""The radar's trading mode (1.570; the owner & advisor, 11.12.2026): from a radar chart, the owner enters, adds to and
closes a position in the IBKR account by hand, its stop and take-profit IBKR's own orders resting at the broker.

What goes to IBKR, all on the radar's own connection (client id CLIENT_ID + 2, never Atlas' or the mentor's):
- the entry: a marketable limit for the day (ibkr.radar_limit: a little past the ask for a buy, under the bid for a
  sale; IBKR attaches a trailing stop only to a limit parent, Error 328), BUY for a long or SELL to open a short, with its
  stop (STP, or IBKR's native TRAIL by a percent) and its take-profit limit as children in one OCA group, good till
  cancelled (ibkr.radar_bracket); what of it didn't fill in 8 seconds cancelled, the legs then cover what did;
- an add: a marketable limit the same way, then the stop and the target resized to the new total;
- the close: the exact shares at the market in the position's OCA group (its fill takes the stop and the target off),
  then what still rests of them cancelled;
- a dragged line: the stop's price (STP), the trailing percent and its starting price (TRAIL, kept a trail), the
  target's limit.

Never an entry or an add: outside the regular session, without a live IBKR bid/ask agreeing with the chart's price
(radar.parity), above the order cap in dollars, a short IBKR doesn't lend easily, beside another book's position or
orders in the symbol (one account nets them: a sale of ours would close Atlas' long), or a second order on a symbol
while one is on its way. The exits (a dragged line, the target, the close) ask only that the trade is the radar's, in
the account logged in now, and its shares are there; the close, the regular session too.

A trade belongs to the account it was opened in: logged into another (paper and live), it isn't seen, touched or
counted. Shares that left the account outside the radar (IBKR's app, another program): its stop and target are
cancelled and the trade is written closed outside, never left to sell what isn't there.

Every trade is written in radar_trades (the store's): its entry, adds and exits with their fills, the stop and target
asked, and whether the radar had marked a floor or a ceiling within the last 3 bars of the chart the owner looked at.
"""
import json
import logging
import math
import threading
import time

from . import radar as rd
from .locktime import TimedLock

log = logging.getLogger("polybot")

DEFAULTS = {"on": True, "unit": 5000.0, "cap": 25000.0, "confirm": True,
            # (1.604, O1, the owner's choice "הזזת סטופ מהירה", PAPER first: a stop / target move or an add's resize is
            #  done on IBKR's echo, not after 3 s of silence. "paper": only when logged into a paper account; "all"
            #  after the owner's OK on PAPER; "off")
            "fast_move": "paper"}
FAST_MOVES = ("off", "paper", "all")
STOP_MIN, STOP_MAX = 0.1, 25.0  # the stop's percent (IBKR's trailing percent too)
TP_MAX = 50.0
BUSY_SAME = "הוראה כבר בדרך ב-"  # (1.613: the two refusals of an order on its way, read by Semi's end-of-day close)
BUSY_OTHER = "הוראה אחרת של הרדאר בדרך"
NEAR_BARS = 3  # a mark "with the trade": within this many bars of the chart's last
SHORT_EASY = 2.5  # IBKR's shortable tick: above 2.5 easy to borrow; 1.5-2.5 hard (a locate); under 1.5 none
RECONCILE_EVERY = 5.0
HOLD_UNKNOWN = 90.0  # an order whose answer never came: nothing more on the symbol for this long (what IBKR did shows by then)
OUTSIDE_TICKS, OUTSIDE_SECS = 3, 10.0  # the account short of the trade's shares this many checks running, this long:
# its shares left outside the radar
LIVE = ("PreSubmitted", "Submitted", "PendingSubmit", "ApiPending", "PendingCancel", "ValidationError")
STOP_TYPES = ("STP", "TRAIL", "STP LMT", "TRAIL LIMIT")

SCHEMA = """CREATE TABLE IF NOT EXISTS radar_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT, sym TEXT, side TEXT, mode TEXT, account TEXT, status TEXT,
    opened REAL, closed REAL, qty REAL, entry_qty REAL, avg REAL, exit_qty REAL, exit_avg REAL, pnl REAL,
    stop_kind TEXT, stop_pct REAL, stop_px REAL, tp_pct REAL, tp_px REAL, oca TEXT, ids TEXT, triangle TEXT,
    events TEXT, execs TEXT, hwm REAL, lwm REAL, note TEXT)"""
COLS = ("id", "sym", "side", "mode", "account", "status", "opened", "closed", "qty", "entry_qty", "avg", "exit_qty",
        "exit_avg", "pnl", "stop_kind", "stop_pct", "stop_px", "tp_pct", "tp_px", "oca", "ids", "triangle", "events",
        "execs", "hwm", "lwm", "note")
JSON_COLS = ("ids", "triangle", "events", "execs")


# ---------- the arithmetic (pure: the tests' own) ----------
def qty_for(dollars, price):
    """Whole shares that dollars buy at price (rounded down: never above the amount asked)."""
    if not price or price <= 0 or not dollars or dollars <= 0:
        return 0
    return int(math.floor(dollars / price + 1e-9))


def fees_of(row):
    """(1.612) The commissions IBKR charged a trade so far (its fee events), in dollars."""
    return round(sum(float(e.get("usd") or 0) for e in (row.get("events") or []) if e.get("kind") == "fee"), 4)


def net_pnl(row):
    """(1.612, the owner: the P&L as IBKR shows it) A closed trade's result: the fills' (exit - entry) x shares, less
    every commission IBKR charged it; None while it isn't closed."""
    if not row.get("entry_qty") or not row.get("exit_qty") or not row.get("exit_avg"):
        return None
    sign = 1 if row["side"] == "long" else -1
    return round((float(row["exit_avg"]) - float(row["avg"])) * float(row["exit_qty"]) * sign - fees_of(row), 2)


def stop_level(side, ref, pct):
    """The stop pct percent from ref: under it for a long, over it for a short."""
    return ref * (1 - pct / 100) if side == "long" else ref * (1 + pct / 100)


def tp_level(side, ref, pct):
    return ref * (1 + pct / 100) if side == "long" else ref * (1 - pct / 100)


def trail_from_drag(side, live, price):
    """A trailing stop dragged to `price` stays a trail (the owner & advisor's formula): its percent from the price now,
    round((live - price) / live * 100, 2) for a long (the line under the price), round((price - live) / live * 100, 2)
    for a short (over it), held to 0.1-25%; its starting price the line's, or where the held percent puts it.
    (pct, trailStopPrice); ValueError on the wrong side of the price."""
    if not live or live <= 0 or not price or price <= 0:
        raise ValueError("אין מחיר חי")
    if side == "long":
        if price >= live:
            raise ValueError("סטופ של לונג חייב להיות מתחת למחיר הנוכחי")
        pct = round((live - price) / live * 100, 2)
    else:
        if price <= live:
            raise ValueError("סטופ של שורט חייב להיות מעל המחיר הנוכחי")
        pct = round((price - live) / live * 100, 2)
    held = min(STOP_MAX, max(STOP_MIN, pct))
    if held != pct:
        price = stop_level(side, live, held)
    return held, rd_px(price)


def check_stop(side, price, last, bid, ask):
    """A static stop's price: under the price now for a long (under the last trade and the bid: a sell stop above the
    bid fires at once), over it for a short, by STOP_MIN percent at least (a stop a cent from the bid is a sale now).
    ValueError otherwise."""
    if not price or price <= 0:
        raise ValueError("מחיר לא תקין")
    if side == "long":
        lim = rd_px(min(x for x in (last, bid) if x) * (1 - STOP_MIN / 100))
        if price > lim:
            raise ValueError(f"סטופ של לונג חייב להיות לפחות {STOP_MIN}% מתחת למחיר (עד {lim})")
    else:
        lim = rd_px(max(x for x in (last, ask) if x) * (1 + STOP_MIN / 100))
        if price < lim:
            raise ValueError(f"סטופ של שורט חייב להיות לפחות {STOP_MIN}% מעל המחיר (מ-{lim})")
    return rd_px(price)


def check_tp(side, price, last, bid, ask):
    """The take-profit's limit: over the price now for a long (over the last trade and the bid), under it for a short."""
    if not price or price <= 0:
        raise ValueError("מחיר לא תקין")
    if side == "long":
        lim = max(x for x in (last, bid) if x)
        if price <= lim:
            raise ValueError(f"טייק פרופיט של לונג חייב להיות מעל המחיר ({lim})")
    else:
        lim = min(x for x in (last, ask) if x)
        if price >= lim:
            raise ValueError(f"טייק פרופיט של שורט חייב להיות מתחת למחיר ({lim})")
    return rd_px(price)



def floor_stop_of(chart, side, bid, ask, now):
    """(1.576; the owner, 14.12.2026: "a stop where the floor ends, or for a short the ceiling", a little under it, the
    team's rules) The stop under the radar's floor for a long, over its ceiling for a short: the latest closed mark of
    today on this chart (never the forming one), the floor under the bid (the ceiling over the ask), not broken since
    (no closed bar after it went through level -/+ tol); the stop at level - tol rounded down to the cent for a long,
    level + tol up for a short (tol: the detector's own "the same level"; a stop exactly at the low is hit by the usual
    retest). {"ok", "why"} or {"ok", "mark": {"ts", "kind", "level", "tol"}, "price", "pct", "ref"}; nothing clamped:
    out of bounds is refused."""
    want = "floor" if side == "long" else "ceiling"
    ref = bid if side == "long" else ask
    if not ref or not bid or not ask:
        return {"ok": False, "why": "אין מחיר חי (Bid/Ask)"}
    if chart.get("tf") == "1d":
        return {"ok": False, "why": "רק בגרף תוך-יומי (דקה או 5 דקות)"}
    today = rd.ny(now).date()
    bars = chart.get("bars") or []
    marks = sorted((m for m in chart.get("signals") or [] if m.get("side") == want and m.get("level")),
                   key=lambda m: m["ts"], reverse=True)
    nm = "רצפה" if side == "long" else "תקרה"
    seen_today = False
    for m in marks:
        if rd.ny(m["ts"]).date() != today:
            break
        seen_today = True
        lvl, tol = float(m["level"]), float(m.get("tol") or 0)
        if side == "long" and not lvl < bid:
            continue
        if side == "short" and not lvl > ask:
            continue
        after = [b for b in bars if b[0] > m["ts"]]
        if side == "long" and any(float(b[3]) < lvl - tol for b in after):
            continue
        if side == "short" and any(float(b[2]) > lvl + tol for b in after):
            continue
        if side == "long":
            price = math.floor((lvl - tol) * 100 + 1e-9) / 100
        else:
            price = math.ceil((lvl + tol) * 100 - 1e-9) / 100
        dist = abs(ref - price)
        pct = round(dist / ref * 100, 2)
        if dist <= (ask - bid) + 1e-9:
            return {"ok": False, "why": f"ה{nm} קרובה מדי: הסטופ {price:g} בתוך המרווח בין ה-Bid ל-Ask"}
        if not STOP_MIN <= pct <= STOP_MAX:
            return {"ok": False, "why": f"ה{nm} {'קרובה' if pct < STOP_MIN else 'רחוקה'} מדי: סטופ של {pct:g}% "
                                        f"(בין {STOP_MIN:g}% ל-{STOP_MAX:g}%)"}
        return {"ok": True, "mark": {"ts": m["ts"], "kind": m.get("kind"), "level": lvl, "tol": round(tol, 4)},
                "price": price, "pct": pct, "ref": ref}
    if not seen_today:
        return {"ok": False, "why": f"אין {nm} של היום בגרף הזה"}
    return {"ok": False, "why": f"אין {nm} של היום {'מתחת' if side == 'long' else 'מעל'} למחיר שעוד לא נשברה"}

def rd_px(p):
    return round(float(p), 2 if p >= 1 else 4)


class Timer:
    """(1.597, the owner: "אני מצפה לפקודות במילי שניות") An order's steps timed, read only, by the wall clock (never the
    trading mode's own clock): from the click (t0) to each step, the IBKR calls' queue wait and run, and IBKR's own steps
    inside the order call. Written once, after the send, as one "timing" event; it never raises."""

    def __init__(self, t0=None):
        self.t0 = float(t0) if t0 else time.time()
        self.steps, self.calls, self.ibkr = [], [], []

    def at(self, k):
        try:
            self.steps.append((k, time.time()))
        except Exception:
            pass

    def before(self):
        try:
            from . import ibkr
            ibkr._LAST.call = None
        except Exception:
            pass

    def after(self, k, inside=None):
        """A gateway call done: its step, its queue and run (when it was a real gateway's), IBKR's own steps."""
        try:
            from . import ibkr
            self.at(k)
            c = ibkr.last_call()
            if c:
                self.calls.append(dict(c, step=k))
            if inside:
                self.ibkr = [(str(a), float(b)) for a, b in inside]
        except Exception:
            pass

    def out(self):
        ms = lambda t: round((t - self.t0) * 1000)
        try:
            return {"ms": {k: ms(t) for k, t in self.steps}, "calls": self.calls,
                    "ibkr_ms": {k: ms(t) for k, t in self.ibkr}, "t0": round(self.t0, 3)}
        except Exception:
            return {}


def near_mark(chart, n=NEAR_BARS):
    """The radar's latest floor or ceiling within the chart's last n bars (the closed ones and the one forming), or None:
    {"side", "kind", "level", "ts", "bars_ago", "forming"}."""
    bars = chart.get("bars") or []
    total = len(bars) + (1 if chart.get("forming") else 0)
    best = None
    for s, forming in [(s, False) for s in chart.get("signals") or []] + [(s, True) for s in chart.get("preview") or []]:
        ago = total - 1 - s["i"]
        if 0 <= ago < n and (best is None or s["ts"] > best["ts"]):
            best = {"side": s["side"], "kind": s.get("kind"), "level": s.get("level"), "ts": s["ts"], "bars_ago": ago,
                    "forming": forming}
    return best


class RadarTrade:
    def __init__(self, atlas, radar, clock=time.time):
        self.atlas, self.radar, self.clock = atlas, radar, clock
        self.lock = TimedLock("trade")  # (1.597: its long holds and waits in ?view=perf; an RLock underneath)
        self._alock = threading.RLock()  # (the fills written in one at a time: the page's polls, the loop and the buttons)
        self._busy = {}  # symbol -> what is on its way
        self._hold = {}  # symbol -> until when nothing is sent on it (an order whose answer never came)
        self._acc = (0.0, None)  # (read at, accounts)
        self._others = {}  # symbol -> (read at, how many live orders other programs have on it)
        self._recon_at = 0.0
        self._resize_tried = {}
        self._short = {}  # trade id -> checks running the account was short of its shares
        self._left = {}  # symbol -> when its leftover orders were last looked for
        self.on_alert = None  # (1.604) fn(sym, why): the page's red toast (the semi robot's alerts)
        store = getattr(atlas, "store", None)
        self._x = store._x if store is not None else None
        if self._x:
            self._x(SCHEMA)

    # ---------- settings ----------
    def settings(self):
        S = dict(DEFAULTS)
        S.update({k: v for k, v in (self.atlas._get("radar_trade") or {}).items() if k in DEFAULTS})
        return S

    def set(self, unit=None, cap=None, on=None, confirm=None, fast_move=None, fast_confirm=None):
        S = self.settings()
        if fast_move is not None:
            if fast_move not in FAST_MOVES:
                raise ValueError("הזזה מהירה: off / paper / all")
            if fast_move == "all" and S.get("fast_move") != "all" and not fast_confirm:
                # (CLAUDE.md: what changes how real money trades, only with the owner's explicit confirm)
                raise ValueError("הזזת סטופ מהירה גם ב-LIVE צריכה אישור מפורש")
            S["fast_move"] = fast_move
        if unit is not None:
            unit = float(unit)
            if not 100 <= unit <= 100000:
                raise ValueError("יחידת בסיס בין $100 ל-$100,000")
            S["unit"] = unit
        if cap is not None:
            cap = float(cap)
            if not 100 <= cap <= 250000:
                raise ValueError("תקרת הוראה בין $100 ל-$250,000")
            S["cap"] = cap
        if on is not None:
            S["on"] = bool(on)
        if confirm is not None:
            S["confirm"] = bool(confirm)
        self.atlas._set("radar_trade", S)
        return S

    def _fast(self, gw, now):
        """(1.604, O1) {"fast": True} for a move / resize done on IBKR's echo, when the setting allows it for the account
        logged in ("paper": a paper account only); {} otherwise (the 3 s as before)."""
        how = self.settings().get("fast_move", "paper")
        if how == "all" or (how == "paper" and self._mode(gw, now)[0] == "paper"):
            return {"fast": True}
        return {}

    # ---------- the ledger ----------
    def _rows(self, where="", args=()):
        if not self._x:
            return []
        out = []
        for r in self._x(f"SELECT {', '.join(COLS)} FROM radar_trades {where}", args):
            d = dict(zip(COLS, r))
            for k in JSON_COLS:
                d[k] = json.loads(d[k]) if d[k] else ({} if k in ("ids", "triangle") else [])
            out.append(d)
        return out

    def _account(self):
        """The account logged in, as last read (None before the first reading)."""
        acc = self._acc[1]
        return acc[0] if acc else None

    def open_row(self, sym, account=None):
        """The symbol's trade sent or open in the account logged in (any account's, before one was read)."""
        acc = account or self._account()
        if acc:
            rows = self._rows("WHERE sym = ? AND status IN ('sending', 'open') AND (account = ? OR account IS NULL) "
                              "ORDER BY id DESC LIMIT 1", (sym, acc))
        else:
            rows = self._rows("WHERE sym = ? AND status IN ('sending', 'open') ORDER BY id DESC LIMIT 1", (sym,))
        return rows[0] if rows else None

    def _insert(self, d):
        d = dict(d)
        for k in JSON_COLS:
            d[k] = json.dumps(d.get(k) if d.get(k) is not None else ({} if k in ("ids", "triangle") else []))
        keys = [k for k in COLS if k != "id" and k in d]
        self._x(f"INSERT INTO radar_trades ({', '.join(keys)}) VALUES ({', '.join('?' * len(keys))})", [d[k] for k in keys])
        return self._x("SELECT MAX(id) FROM radar_trades")[0][0]

    def _update(self, rid, **f):
        for k in JSON_COLS:
            if k in f:
                f[k] = json.dumps(f[k])
        self._x(f"UPDATE radar_trades SET {', '.join(k + ' = ?' for k in f)} WHERE id = ?", list(f.values()) + [rid])

    def _event(self, row, kind, **f):
        fresh = self._rows("WHERE id = ?", (row["id"],))
        ev = list((fresh[0] if fresh else row).get("events") or []) + [dict(f, kind=kind, t=self.clock())]
        self._update(row["id"], events=ev)
        row["events"] = ev
        return ev

    def ledger(self, limit=50):
        return self._rows("ORDER BY id DESC LIMIT ?", (int(limit),))

    def history(self, limit=100):
        """(1.602, the owner: "היסטוריית עסקאות: שם המניה, רווח הפסד בדולרים ובאחוזים, מחיר כניסה, מחיר ממוצע, זמן כניסה,
        משך זמן הטרייד") One short line per trade, newest first: the first order's own fill price (the entry), the average
        with the adds, the result in $ and in % of the money put in, the minutes held, and the mark it was entered on."""
        out = []
        for r in self.ledger(limit):
            ev = r.get("events") or []
            fills = [e for e in ev if e.get("kind") == "fill" and e.get("of") == "entry" and e.get("qty") and e.get("price")]
            q = sum(float(e["qty"]) for e in fills)
            entry = sum(float(e["qty"]) * float(e["price"]) for e in fills) / q if q else r.get("avg")
            n = float(r.get("entry_qty") or r.get("exit_qty") or r.get("qty") or 0)
            cost = n * float(r.get("avg") or 0)
            pnl = r.get("pnl")
            m = (r.get("triangle") or {}).get("entry") or {}
            out.append({"id": r["id"], "sym": r["sym"], "side": r["side"], "mode": r["mode"], "status": r["status"],
                        "qty": n, "entry": round(entry, 4) if entry else None,
                        "avg": round(float(r["avg"]), 4) if r.get("avg") else None,
                        "exit": round(float(r["exit_avg"]), 4) if r.get("exit_avg") else None,
                        "pnl": pnl, "pnl_pct": round(pnl / cost * 100, 2) if pnl is not None and cost else None,
                        "opened": r.get("opened"), "closed": r.get("closed"),
                        "adds": len((r.get("ids") or {}).get("adds") or []),
                        "mark": {k: m.get(k) for k in ("side", "kind", "level", "ts")} if m else None})
        return out

    def holds(self, sym):
        """(Atlas' books and the mentor ask this, as they ask the mentor's) Why no other book trades a symbol now: the
        radar's trade open in it, in the account logged in. None when there's none."""
        r = self.open_row(sym) if self._x else None
        if r:
            return f"יש עסקה פתוחה של מצב המסחר ברדאר ב-{sym}: ספר אחר לא נכנס לידה (אותו חשבון)"
        return None

    # ---------- what the trading mode stands on ----------
    def _gw(self):
        return self.radar._gw(self.clock())

    def _mode(self, gw, now, fresh=False):
        """("live" | "paper", account, why not) from the accounts this login manages (read again for every order: a
        login moved from paper to live in between is seen); why not: the kind Atlas is set to isn't the kind logged in
        (the same check Atlas makes before any order)."""
        from . import ibkr
        at, acc = self._acc
        if fresh or acc is None or now - at > 60:
            try:
                acc = gw.accounts() if hasattr(gw, "accounts") else []
            except Exception as e:
                return None, None, f"IBKR לא החזיר חשבון: {e}"
            self._acc = (now, acc)
        if not acc:
            return None, None, "IBKR לא החזיר חשבון"
        mode = "paper" if all(a.startswith(ibkr.PAPER_PREFIX) for a in acc) else "live"
        want = self.atlas.settings().get("ibkr_mode", "paper") if hasattr(self.atlas, "settings") else mode
        return mode, acc[0], ibkr.account_problem(acc, want)

    def _quote(self, sym):
        x = self.radar._stream.get(sym) or {}
        last = x.get("last") or ((x.get("bars") or [[None] * 5])[-1][4])
        return {"bid": x.get("bid"), "ask": x.get("ask"), "last": last, "at": x.get("at"), "quote_at": x.get("quote_at")}

    def _fresh(self, sym, tf="1m", preset="balanced", spring=True):
        """The radar's feed for this symbol brought up to now (the trading mode reads it every second or two)."""
        now = self.clock()
        # (1.599, the speed team: the feed fresh already (the loop follows every 2 s), the radar's lock never taken: an
        #  order never waits behind a chart being read)
        if not self.radar._followed or now - self.radar._stream_at > 2:
            with self.radar.lock:
                if not self.radar._followed or now - self.radar._stream_at > 2:
                    self.radar.follow(now)
        self.radar._prefetch([(sym, tf)], now)  # (1.597: outside the radar's lock; a stale read refreshed in the background)

    def _others_on(self, gw, sym, now, fresh=False):
        at, n = self._others.get(sym, (0, None))
        if fresh or n is None or now - at > 15:
            try:
                n = (gw.radar_book(sym, others=True) or {}).get("others")
            except Exception:
                n = None
            self._others[sym] = (now, n)
        return n

    def _blocked(self, sym, gw, book, now, entering, fresh=False, session=False, side=None):
        """Why the trading mode sends nothing on this symbol now (None: it may). An entry or an add (entering, or an add:
        entering "add") every check; the exits only: the trade is the radar's in the account logged in, its shares are in
        the account in its direction, and (session: the close, a market order) the regular session."""
        if gw is None:
            return "אין חיבור ל-IBKR"
        mode, acc, why = self._mode(gw, now, fresh)
        if acc is None:
            return why
        row = self.open_row(sym, acc)
        acct = float((book or {}).get("shares") or 0)
        mine = (row.get("qty") or 0) if row else 0
        signed = (mine if row["side"] == "long" else -mine) if mine else 0
        if entering is not True:  # (the exits, and an add's own checks first)
            if not row or not mine:
                return "אין עסקה פתוחה של הרדאר בסימול הזה (בחשבון המחובר)"
            if acct * signed <= 0:
                return f"בחשבון אין פוזיציה ב-{sym} בכיוון של העסקה (רשום {signed:g}, בחשבון {acct:g})"
            if (session or entering) and rd.session_state(now, False) != "open":
                return "רק בשעות המסחר הרגילות (ניו יורק): הוראה לשוק לא מתקבלת מחוצן"
            if not entering:
                return None
        S = self.settings()
        if not S["on"]:
            return "מצב המסחר כבוי בהגדרות"
        if sym not in self.radar.settings()["symbols"]:
            return f"{sym} לא ברשימת הרדאר"
        if rd.session_state(now, False) != "open":
            return "רק בשעות המסחר הרגילות (ניו יורק): הוראה לשוק לא מתקבלת מחוצן"
        if why:
            return why
        if entering is True:
            if row:
                return "כבר יש עסקה פתוחה של הרדאר בסימול הזה"
            if acct:
                held = "לונג" if acct > 0 else "שורט"
                if side and (acct > 0) != (side == "long"):  # (1.598, the owner: the other way, said plainly)
                    return (f"אתה כבר בפוזיציה {held} ב-{sym} ({abs(acct):g} מניות), בכיוון הנגדי ל"
                            f"{'לונג' if side == 'long' else 'שורט'}: לא נכנסים")
                return (f"יש בחשבון פוזיציה {held} ב-{sym} ({abs(acct):g} מניות) שלא נפתחה כאן (אטלס / המנטור / ידנית): "
                        "לא נכנסים לידה")
            busy = self._atlas_open(sym)
            if busy:
                return busy
        n = self._others_on(gw, sym, now, fresh=fresh)
        if n:
            return f"יש ב-{sym} {n} הוראות פתוחות של תוכנה אחרת (אטלס / המנטור / האפליקציה של IBKR): לא נוגעים"
        return None

    def _atlas_open(self, sym):
        """Atlas' and the mentor's records sent or open in the symbol (any strategy), in the mode set."""
        try:
            mode = self.atlas.settings().get("ibkr_mode", "paper")
            orders = self.atlas._get("ibkr", {"orders": {}}).get("orders") or {}
        except Exception:
            return None
        for o in orders.values():
            if o.get("symbol") == sym and o.get("status") in ("sent", "open") and o.get("mode", "paper") == mode:
                return f"יש ב-{sym} עסקה של אטלס / המנטור (נשלחה / פתוחה): לא נכנסים לידה (אותו חשבון)"
        return None

    def _parity(self, sym):
        """The chart's price against IBKR's bid / ask now, the bid / ask fresh (a frozen quote fails, even with the bars
        still moving)."""
        q = self._quote(sym)
        p = rd.parity(q["last"], q["bid"], q["ask"])
        seen = q.get("quote_at") or q.get("at") or 0
        if p["ok"] and self.clock() - seen > rd.STALE_AFTER:
            p = dict(p, ok=False, why=f"ה-Bid/Ask של IBKR לא זזו {int(self.clock() - seen)} שניות")
        return q, p

    # ---------- the trading mode's view ----------
    def state(self, sym, tf="1m", preset="balanced", spring=True, since=0):
        sym = str(sym or "").upper()
        now = self.clock()
        self._fresh(sym, tf, preset, spring)
        with self.radar.lock:
            chart = self.radar.chart(sym, tf, preset, spring, since, now)
        gw = self._gw()
        book, err = None, None
        if gw is not None and hasattr(gw, "radar_book"):
            try:
                book = gw.radar_book(sym)
            except Exception as e:
                err = f"{type(e).__name__}: {e}"[:200]
        mode = acc = None
        if gw is not None:
            mode, acc, _ = self._mode(gw, now)
        if book is not None and sym not in self._busy:
            self._apply(sym, book, now)
        q, p = self._parity(sym)
        row = self.open_row(sym)
        legs = (book or {}).get("legs") or []
        pos = self._position(sym, row, book, q)
        if row:
            blocked = self._blocked(sym, gw, book, now, False)
            blocked_add = blocked or self._blocked(sym, gw, book, now, "add")
            blocked_close = blocked or self._blocked(sym, gw, book, now, False, session=True)
        else:
            blocked = blocked_add = blocked_close = self._blocked(sym, gw, book, now, True)
        return {"chart": chart, "sym": sym, "now": now, "mode": mode, "quote": q, "parity": p, "settings": self.settings(),
                "session": rd.session_state(now, False), "position": pos, "trade": row and self._public(row),
                "legs": self._legs(row, legs, q), "blocked": blocked, "blocked_add": blocked_add,
                "blocked_close": blocked_close, "busy": self._busy.get(sym) or self._held(sym, now),
                "error": err, "mark": near_mark(chart), "limit": self._limits(q)}

    @staticmethod
    def _limits(q):
        from . import ibkr
        if not q.get("bid") or not q.get("ask"):
            return None
        return {"buy": ibkr.radar_limit("BUY", q["bid"], q["ask"]), "sell": ibkr.radar_limit("SELL", q["bid"], q["ask"])}

    def _held(self, sym, now):
        until = self._hold.get(sym)
        return "ממתין לתשובה של IBKR על ההוראה הקודמת" if until and now < until else None

    def _public(self, row):
        return {k: row[k] for k in COLS if k not in ("execs", "account")}

    def _position(self, sym, row, book, q):
        acct = float((book or {}).get("shares") or 0)
        last = q.get("last")
        if row and (row.get("qty") or 0) > 0:
            shares = row["qty"] if row["side"] == "long" else -row["qty"]
            avg, own = row["avg"], True
        elif acct:
            shares, avg, own = acct, (book or {}).get("avg"), False
        else:
            return None
        upl = (last - avg) * shares if last and avg else None
        pct = ((last / avg - 1) * (1 if shares > 0 else -1) * 100) if last and avg else None
        return {"side": "long" if shares > 0 else "short", "shares": abs(shares), "avg": avg, "upl": upl, "upl_pct": pct,
                "own": own, "account": acct}

    def _legs(self, row, legs, q):
        """The position's stop and target as the chart draws them: {"stop": {id, kind, price, pct, est}, "tp": {id, price}}
        (the trade's own when its ids are known; a trailing stop's price now estimated from the best price seen)."""
        if not row:
            return {}
        out_act = "SELL" if row["side"] == "long" else "BUY"
        ids = row.get("ids") or {}
        working = {ids.get("parent")} | set(ids.get("adds") or []) | set(ids.get("closes") or [])
        cand = [g for g in legs if g["action"] == out_act and g["status"] in LIVE and g["id"] not in working]
        cand.sort(key=lambda g: (g["id"] not in (ids.get("stop"), ids.get("tp")), g["id"]))
        out = {}
        for g in cand:
            if g["type"] in STOP_TYPES and "stop" not in out:
                if g["type"].startswith("TRAIL"):
                    pct = g["trail_pct"]
                    base = g["trail_stop"]
                    est = None
                    if pct:
                        if row["side"] == "long":
                            hw = max([x for x in (row.get("hwm"), q.get("last"), row.get("avg")) if x] or [0])
                            est = max(base or 0, hw * (1 - pct / 100)) or None
                        else:
                            lw = min([x for x in (row.get("lwm"), q.get("last"), row.get("avg")) if x] or [0])
                            est = min(base or 1e18, lw * (1 + pct / 100)) if lw else base
                    out["stop"] = {"id": g["id"], "kind": "trail", "pct": pct, "price": rd_px(est) if est else base,
                                   "start": base, "qty": g["qty"] - (g.get("filled") or 0)}
                else:
                    out["stop"] = {"id": g["id"], "kind": "static", "price": g["aux"], "qty": g["qty"] - (g.get("filled") or 0)}
            elif g["type"] == "LMT" and "tp" not in out:
                out["tp"] = {"id": g["id"], "price": g["lmt"], "qty": g["qty"] - (g.get("filled") or 0)}
        return out

    @staticmethod
    def _exec_key(x):
        """IBKR's execution id without its last part: a corrected execution comes again with that part changed, and is
        the same fill (never counted twice)."""
        e = str(x)
        return e.rsplit(".", 1)[0] if e.count(".") >= 2 else e

    # ---------- the fills: the ledger kept with IBKR's ----------
    def _apply(self, sym, book, now):
        """This connection's fills on the symbol not yet in its open trade written in (each once, by IBKR's execution
        id): its shares, its entry's and its exits' average prices, its result once flat; the trailing stop's best price
        kept; shares that left the account outside the radar seen; the stop and the target resized to the trade's shares
        when they aren't (an entry or an add partly filled)."""
        with self._alock:
            return self._apply_in(sym, book, now)

    def _apply_in(self, sym, book, now):
        row = self.open_row(sym)
        if not row:
            return None
        # (1.576: what's kept is already each fill's key: taken as it is. Keyed again it lost one more part, and IBKR's
        #  fill "….01.01" was counted anew at every look: the PLTR trade of 14.12.2026 wrote its 27 shares 97 times)
        seen = set(row.get("execs") or [])
        ids = dict(row.get("ids") or {})
        f = {}
        new, keys = [], set()
        for x in book.get("fills") or []:
            k = self._exec_key(x["exec"])
            if k in seen or k in keys or (x.get("time") or now) < row["opened"] - 5:
                continue
            keys.add(k)
            new.append(x)
        new.sort(key=lambda x: (x.get("time") or 0, x["exec"]))
        qty, eq, avg, xq, xavg = row.get("qty") or 0, row.get("entry_qty") or 0, row.get("avg") or 0, row.get("exit_qty") or 0, row.get("exit_avg") or 0
        events = list(row.get("events") or [])
        into = "BOT" if row["side"] == "long" else "SLD"
        out_act = "SELL" if row["side"] == "long" else "BUY"
        if not ids.get("stop"):  # (an entry whose answer never came: its orders known by what rests)
            legs = self._legs(dict(row, ids=ids), book.get("legs") or [], self._quote(sym))
            if legs.get("stop"):
                ids["stop"] = legs["stop"]["id"]
                if legs.get("tp"):
                    ids["tp"] = legs["tp"]["id"]
                f["ids"] = ids
        for x in new:
            seen.add(self._exec_key(x["exec"]))
            if x["side"] == into:
                if not ids.get("parent") and not eq:
                    ids["parent"] = x["order"]
                    f["ids"] = ids
                avg = (avg * eq + x["price"] * x["shares"]) / (eq + x["shares"])
                eq += x["shares"]
                qty += x["shares"]
                kind = "entry" if x["order"] == ids.get("parent") else "add"
            else:
                xavg = (xavg * xq + x["price"] * x["shares"]) / (xq + x["shares"])
                xq += x["shares"]
                qty -= x["shares"]
                kind = ("stop" if x["order"] == ids.get("stop") else "tp" if x["order"] == ids.get("tp")
                        else "close" if x["order"] in (ids.get("closes") or []) else "exit")
            events.append({"kind": "fill", "of": kind, "qty": x["shares"], "price": x["price"], "order": x["order"],
                           "t": x.get("time") or now})
        fee = self._fees_in(seen, events, book, now)
        if fee:
            f["events"] = events
        if new:
            f.update(execs=sorted(seen), qty=round(qty, 6), entry_qty=eq, avg=avg, exit_qty=xq, exit_avg=xavg or None, events=events)
            if row["status"] == "sending" and eq:
                f["status"] = "open"
            if eq and qty <= 1e-9:
                f.update(status="closed", closed=now, qty=0)
                f["pnl"] = net_pnl(dict(row, **f))  # (1.612: net of IBKR's commissions, as IBKR shows it)
        last = self._quote(sym).get("last")
        if last and (row["status"] == "open" or f.get("status") == "open"):
            if row["side"] == "long" and last > (row.get("hwm") or 0):
                f["hwm"] = last
            if row["side"] == "short" and (not row.get("lwm") or last < row["lwm"]):
                f["lwm"] = last
        own_live = [g for g in book.get("legs") or [] if g["status"] in LIVE]
        # (an entry IBKR never filled and nothing of it rests: the trade never was)
        if row["status"] == "sending" and not eq and not new and now - row["opened"] > 120 and not own_live:
            f.update(status="cancelled", closed=now, note=((row.get("note") or "") + " · הכניסה לא התמלאה").strip(" ·"))
        if f:
            self._update(row["id"], **f)
        row = self.open_row(sym)
        if row and row["status"] == "open" and (row.get("qty") or 0) > 0 and sym not in self._busy:
            if not self._outside(sym, row, book, now, own_live):
                self._cover(sym, row, book, now)
        return self.open_row(sym)

    def _fees_in(self, execs, events, book, now):
        """(1.612) IBKR's commission of each of the trade's executions, appended to its events once (a fee event each);
        how many were added."""
        have = {e.get("exec") for e in events if e.get("kind") == "fee"}
        n = 0
        for x in book.get("fills") or []:
            k = self._exec_key(x["exec"])
            if x.get("fee") is None or k not in execs or k in have:
                continue
            have.add(k)
            events.append({"kind": "fee", "exec": k, "usd": float(x["fee"]), "t": now})
            n += 1
        return n

    def _late_fees(self, gw, now, acc):
        """(1.612) A trade closed today whose commissions aren't all in yet (IBKR's report comes a moment after the fill):
        read again and its result made net of them."""
        books, tried = {}, self.__dict__.setdefault("_fee_tried", {})
        # (the day's trades: after a restart IBKR sends the day's executions and their commissions again; a trade read
        #  again at most once a minute after its first 15 minutes)
        for r in self._rows("WHERE status = 'closed' AND closed > ? AND (account = ? OR account IS NULL)", (now - 16 * 3600, acc)):
            execs = set(r.get("execs") or [])
            have = {e.get("exec") for e in r.get("events") or [] if e.get("kind") == "fee"}
            if not execs or execs <= have or r["sym"] in self._busy:
                continue
            if now - float(r.get("closed") or now) > 900 and now - tried.get(r["id"], 0) < 60:
                continue
            tried[r["id"]] = now
            try:
                if r["sym"] not in books:
                    books[r["sym"]] = gw.radar_book(r["sym"])
                with self._alock:
                    r = self._rows("WHERE id = ?", (r["id"],))[0]
                    events = list(r.get("events") or [])
                    if self._fees_in(set(r.get("execs") or []), events, books[r["sym"]], now):
                        r2 = dict(r, events=events)
                        self._update(r["id"], events=events, pnl=net_pnl(r2))
            except Exception as e:
                log.warning("Radar trade: fees %s: %s", r["sym"], e)

    def _working(self, row, legs):
        """The trade's own entry, add or close still working at IBKR (its shares aren't settled yet)."""
        ids = row.get("ids") or {}
        working = {ids.get("parent")} | set(ids.get("adds") or []) | set(ids.get("closes") or [])
        return any(g["id"] in working and g["status"] in LIVE for g in legs)

    def _outside(self, sym, row, book, now, own_live):
        """Shares of the trade that left the account outside the radar (IBKR's app, another program), seen OUTSIDE_TICKS
        checks running over OUTSIDE_SECS seconds at least (IBKR's fill can come after its position) with nothing of the radar's working: the account flat or turned, its stop and target cancelled and
        the trade written closed outside; fewer shares, the trade's shares cut to the account's (its legs then resized).
        True when the trade was closed so."""
        sign = 1 if row["side"] == "long" else -1
        held = float(book.get("shares") or 0) * sign
        if held >= row["qty"] - 1e-9 or self._working(row, own_live):
            self._short.pop(row["id"], None)
            return False
        n, first = self._short.get(row["id"], (0, now))
        self._short[row["id"]] = (n + 1, first)
        if n + 1 < OUTSIDE_TICKS or now - first < OUTSIDE_SECS:
            return False
        self._short.pop(row["id"], None)
        if held > 1e-9:
            self._update(row["id"], qty=held)
            self._event(row, "outside", qty_was=row["qty"], qty=held)
            return False
        gw = self._gw()
        gone = []
        for g in own_live:
            try:
                if gw is not None and gw.radar_cancel(sym, g["id"]):
                    gone.append(g["id"])
            except Exception as e:
                log.warning("Radar trade: cancel %s %s: %s", sym, g["id"], e)
        self._update(row["id"], status="closed_outside", closed=now, qty=0,
                     note=((row.get("note") or "") + " · הפוזיציה נסגרה מחוץ לרדאר: הסטופ וה-TP בוטלו").strip(" ·"))
        self._event(row, "closed_outside", account=held * sign, cancelled=gone,
                    left=[g["id"] for g in own_live if g["id"] not in gone])
        return True

    def _cover(self, sym, row, book, now):
        """The trade's own stop and target (by their ids, never the entry or a close) cover its shares exactly: what of
        each is still to fill made the trade's shares (never more than the account holds in its direction), tried once a
        minute a leg, and not while an entry, an add or a close of it is still working. A trailing stop keeps its percent
        and starts from where it stands now."""
        legs = book.get("legs") or []
        if self._working(row, legs):
            return
        ids = row.get("ids") or {}
        sign = 1 if row["side"] == "long" else -1
        want = min(row["qty"], max(0.0, float(book.get("shares") or 0) * sign))
        if want <= 0:
            return
        gw = self._gw()
        est = (self._legs(row, legs, self._quote(sym)).get("stop") or {})
        for g in legs:
            if g["id"] not in (ids.get("stop"), ids.get("tp")) or g["status"] not in ("PreSubmitted", "Submitted"):
                continue
            if g["type"] not in ("STP", "TRAIL", "LMT"):
                continue
            done = g.get("filled") or 0
            if abs((g["qty"] - done) - want) < 1e-6:
                continue
            if now - self._resize_tried.get(g["id"], 0) < 60 or gw is None:
                continue
            self._resize_tried[g["id"]] = now
            extra = {}
            if g["type"] == "TRAIL" and est.get("id") == g["id"] and est.get("price"):
                extra["trailStopPrice"] = float(est["price"])
            try:
                r = gw.radar_modify(sym, g["id"], totalQuantity=done + want, **extra)
                self._event(row, "resize", order=g["id"], qty=done + want, ok=r.get("ok"), why=r.get("why"))
            except Exception as e:
                log.warning("Radar trade: resize %s %s: %s", sym, g["id"], e)

    def tick(self, now=None):
        """Every few seconds (the radar's loop): the open trades' fills taken in, even with the page closed; and the
        orders a trade closed a moment ago left resting cancelled."""
        now = now or self.clock()
        if not self._x or now - self._recon_at < RECONCILE_EVERY:
            return
        self._recon_at = now
        gw = self._gw()
        if gw is None or not hasattr(gw, "radar_book"):
            return
        self._late(gw, now)
        _, acc, _ = self._mode(gw, now)
        if acc is None:
            return
        rows = self._rows("WHERE status IN ('sending', 'open') AND (account = ? OR account IS NULL)", (acc,))
        for row in rows:
            if row["sym"] in self._busy:
                continue
            try:
                self._apply(row["sym"], gw.radar_book(row["sym"]), now)
            except Exception as e:
                log.warning("Radar trade: %s: %s", row["sym"], e)
        self._late_fees(gw, now, acc)
        done = self._rows("WHERE status NOT IN ('sending', 'open') AND closed > ? AND (account = ? OR account IS NULL)",
                          (now - 900, acc))
        for sym in {r["sym"] for r in done}:
            if sym in self._busy or self.open_row(sym, acc) or now - self._left.get(sym, 0) < 30:
                continue
            self._left[sym] = now
            try:
                legs = [g for g in (gw.radar_book(sym).get("legs") or []) if g["status"] in ("PreSubmitted", "Submitted")]
                for g in legs:
                    ok = gw.radar_cancel(sym, g["id"])
                    log.warning("Radar trade: %s: order %s left after the trade closed, cancelled: %s", sym, g["id"], ok)
            except Exception as e:
                log.warning("Radar trade: leftovers %s: %s", sym, e)

    def _late(self, gw, now):
        """(1.604, O1) A move done on IBKR's echo and refused after it: said on the trade (an event, its stop and target
        read again from IBKR's own legs) and in a red toast."""
        try:
            got = gw.take_late_refused() if hasattr(gw, "take_late_refused") else []
        except Exception:
            got = []
        for x in got:
            sym = x["sym"]
            self._resize_tried.pop(x["order"], None)  # (a resize refused: tried again at once, not in a minute)
            book = None
            try:
                book = gw.radar_book(sym)
                self._apply(sym, book, now)  # (the chaos review: the fills first, a stop that fired is no alarm)
            except Exception as e:
                log.warning("Radar trade: late answer %s: %s", sym, e)
            row = self.open_row(sym)
            if x.get("gone"):
                # (cancelled: by its OCA sibling's fill (the trade closed: nothing to say) or by the change itself)
                legs = self._legs(row, (book or {}).get("legs") or [], self._quote(sym)) if row else {}
                if not row or legs.get("stop"):
                    continue
                msg = "IBKR ביטלה את הסטופ אחרי השינוי: הפוזיציה פתוחה בלי סטופ באינטראקטיב! לבדוק עכשיו"
            else:
                msg = f"IBKR דחתה מאוחר את השינוי ({x.get('why') or 'בלי הסבר'}): ההוראה נשארה כמו שהייתה"
            if row:
                self._event(row, "move_gone_late" if x.get("gone") else "move_refused_late", order=x["order"],
                            code=x.get("code"), why=x.get("why"))
                try:
                    legs = self._legs(row, (book or gw.radar_book(sym)).get("legs") or [], self._quote(sym))
                    f = {}
                    if legs.get("stop"):
                        f.update({"stop_px": legs["stop"]["price"]}, **({"stop_pct": legs["stop"]["pct"]}
                                                                        if legs["stop"]["kind"] == "trail" else {}))
                    if legs.get("tp"):
                        f["tp_px"] = legs["tp"]["price"]
                    if f:
                        self._update(row["id"], **f)
                except Exception as e:
                    log.warning("Radar trade: late refusal %s: %s", sym, e)
            log.warning("Radar trade: %s: %s", sym, msg)
            if self.on_alert:
                try:
                    self.on_alert(sym, msg)
                except Exception:
                    pass

    # ---------- the owner's buttons ----------
    def _begin(self, sym, what):
        with self.lock:
            if sym in self._busy:
                raise ValueError(f"{BUSY_SAME}{sym} ({self._busy[sym]}): לחכות לתשובה")
            if self._busy:
                raise ValueError(f"{BUSY_OTHER}: לחכות לתשובה")
            held = self._held(sym, self.clock())
            if held:
                raise ValueError(held)
            self._busy[sym] = what
            self._hold.pop(sym, None)

    def _end(self, sym):
        with self.lock:
            self._busy.pop(sym, None)

    def _unknown(self, sym, row, what, e):
        """An order whose answer never came (the gateway slow, the connection lost): what IBKR did isn't known. Nothing
        more is sent on the symbol for a while, and the owner is told to look."""
        self._hold[sym] = self.clock() + HOLD_UNKNOWN
        if row:
            self._event(row, "unknown", what=what, error=f"{type(e).__name__}: {e}"[:200])
        return ValueError(f"לא הגיעה תשובה מ-IBKR על ה{what}: לא ידוע אם נשלחה. לא נשלח עוד כלום על {sym} "
                          f"ל-{int(HOLD_UNKNOWN)} שניות; לבדוק באינטראקטיב")

    def _size(self, side, sizing, q, cap, limit):
        ref = q["ask"] if side == "long" else q["bid"]
        mode, val = (sizing or {}).get("mode", "usd"), float((sizing or {}).get("value") or 0)
        qty = qty_for(val, ref) if mode == "usd" else int(val)
        if qty < 1:
            raise ValueError("הכמות יוצאת פחות ממניה אחת")
        top = max(ref, limit)
        if qty * top > cap + 1e-6:
            raise ValueError(f"ההוראה עד ${qty * top:,.0f} מעל התקרה ${cap:,.0f} להוראה אחת")
        return qty, ref

    def _shortable(self, gw, sym, qty):
        try:
            s = gw.shortable(sym) if hasattr(gw, "shortable") else None
        except Exception as e:
            s = None
            log.warning("Radar trade: shortable %s: %s", sym, e)
        if not s:
            raise ValueError("IBKR לא ענתה אם אפשר לשרטט את המניה: לא נשלח")
        if s["tick"] <= SHORT_EASY:
            raise ValueError(f"IBKR לא משאילה את {sym} בקלות כרגע (shortable {s['tick']:g}): לא נשלח שורט")
        if s.get("shares") is not None and s["shares"] < qty:
            raise ValueError(f"IBKR משאילה רק {s['shares']:g} מניות של {sym}: פחות מ-{qty}")
        return s

    def enter(self, sym, side, sizing, stop_kind="trail", stop_pct=2.0, tp_pct=None, tf="1m", preset="balanced", spring=True,
              stop_floor=None, limit_fn=None, wait=None, stop_px=None, t0=None):
        """Into a long or a short: the marketable limit with its stop and target, after every check. {"ok", "trade", ...}.
        (1.591, the semi-automatic mode: limit_fn(action, bid, ask) its own limit, wait its own seconds for the fill,
        stop_px a static stop's exact price, under a floor.)"""
        from . import ibkr
        sym = str(sym or "").upper()
        if side not in ("long", "short"):
            raise ValueError("כיוון לא תקין")
        if stop_kind not in ("trail", "static"):
            raise ValueError("סוג סטופ לא תקין")
        stop_pct = float(stop_pct)
        if not STOP_MIN <= stop_pct <= STOP_MAX:
            raise ValueError(f"מרחק הסטופ בין {STOP_MIN}% ל-{STOP_MAX:g}%")
        tp_pct = float(tp_pct) if tp_pct else None
        if tp_pct is not None and not 0.1 <= tp_pct <= TP_MAX:
            raise ValueError("טייק פרופיט בין 0.1% ל-50%")
        T = Timer(t0)
        self._begin(sym, "כניסה")
        try:
            T.at("begun")
            now = self.clock()
            self._fresh(sym, tf, preset, spring)
            T.at("fresh")
            gw = self._gw()
            T.before()
            book = gw.radar_book(sym) if gw is not None else None
            T.after("book")
            T.before()
            why = self._blocked(sym, gw, book, now, True, fresh=True, side=side)
            T.after("checks")
            if why:
                raise ValueError(why)
            q, p = self._parity(sym)
            if not p["ok"]:
                raise ValueError(f"בדיקת מחיר מול IBKR נכשלה: {p['why']}")
            S = self.settings()
            action = "BUY" if side == "long" else "SELL"
            limit = (limit_fn or ibkr.radar_limit)(action, q["bid"], q["ask"])
            qty, ref = self._size(side, sizing, q, S["cap"], limit)
            if side == "short":
                T.before()
                self._shortable(gw, sym, qty)
                T.after("shortable")
                # (1.593, the chaos review: IBKR's lending answer can take seconds; the limit, the size and the stop over
                #  the ask from the price after it, never one read before the wait)
                q, p = self._parity(sym)
                if not p["ok"]:
                    raise ValueError(f"בדיקת מחיר מול IBKR נכשלה: {p['why']}")
                limit = (limit_fn or ibkr.radar_limit)(action, q["bid"], q["ask"])
                qty2, ref = self._size(side, sizing, q, S["cap"], limit)
                qty = min(qty, qty2)
            # (the stop from the side it is sold / bought back at: the bid under a long, the ask over a short; and
            #  farther than the spread, or the quote's own width would set it off)
            base = q["bid"] if side == "long" else q["ask"]
            floor = None
            if stop_floor is not None:
                # (1.576: under the floor / over the ceiling the owner saw, resolved again now: another mark, refused)
                floor = self._floor(sym, side, tf, preset, spring, now)
                if not floor.get("ok"):
                    raise ValueError(floor["why"])
                if abs(float(floor["mark"]["ts"]) - float(stop_floor)) > 1e-6:
                    raise ValueError("הרצפה / התקרה בגרף השתנתה מאז שנבדקה: לבדוק שוב")
                stop, stop_pct = floor["price"], floor["pct"]
            elif stop_px is not None:
                # (a function of the price now: the semi-automatic stop under a floor, held 0.2%-3% under it; 1.612: a
                #  trailing stop starts there too, trailing by that distance in percent, the floor checked again either way)
                got = stop_px(base) if callable(stop_px) else stop_px
                if got is None:
                    raise ValueError("המחיר כבר מתחת לרצפה: לא נכנסים" if side == "long" else "המחיר כבר מעל התקרה: לא נכנסים")
                stop = rd_px(float(got[0] if isinstance(got, (tuple, list)) else got))
                if (side == "long" and stop >= base) or (side == "short" and stop <= base):
                    raise ValueError("המחיר כבר עבר את הסטופ: לא נכנסים")
                stop_pct = round(abs(base - stop) / base * 100, 3)
            else:
                stop = rd_px(stop_level(side, base, stop_pct))
            if abs(base - stop) <= (q["ask"] - q["bid"]) + 1e-9:
                raise ValueError(f"סטופ של {stop_pct:g}% קרוב מהמרווח בין ה-Bid ל-Ask: להרחיק אותו")
            tp = rd_px(tp_level(side, ref, tp_pct)) if tp_pct else None
            mark = None  # (1.599, S4 of the speed team: the mark near the price is bookkeeping, read after the send)
            mode, acc, _ = self._mode(gw, now)
            rid = self._insert({"sym": sym, "side": side, "mode": mode, "account": acc, "status": "sending", "opened": now,
                                "qty": 0, "entry_qty": 0, "avg": 0, "exit_qty": 0, "stop_kind": stop_kind,
                                "stop_pct": stop_pct, "stop_px": stop, "tp_pct": tp_pct, "tp_px": tp, "ids": {},
                                "triangle": {"entry": mark, "tf": tf, "preset": preset},
                                "events": [{"kind": "entry", "t": now, "qty": qty, "ref": ref, "limit": limit, "bid": q["bid"],
                                            "ask": q["ask"], "last": q["last"], "stop_kind": stop_kind, "stop_pct": stop_pct,
                                            "stop": stop, "tp_pct": tp_pct, "tp": tp, "mark": mark, "tf": tf,
                                            **({"floor": floor["mark"]} if floor else {})}], "execs": []})
            T.at("ready")
            T.before()
            try:
                r = gw.radar_enter(sym, action, qty, limit, stop_kind, stop_pct, stop, tp,
                                   **({"wait": float(wait)} if wait is not None else {}))
            except (ibkr.OrderRefused, ibkr.NotSent) as e:
                self._update(rid, status="refused", closed=self.clock(), note=str(e)[:300])
                raise ValueError(str(e))
            except Exception as e:  # (what IBKR did isn't known: the trade stays "sending", holding the symbol)
                self._update(rid, note="לא הגיעה תשובה מ-IBKR: לא ידוע אם נשלחה")
                raise self._unknown(sym, self._rows("WHERE id = ?", (rid,))[0], "כניסה", e)
            T.after("sent", r.get("steps"))
            mark = self._mark_nowait(sym, tf, preset, spring, now)
            T.at("mark")
            self._update(rid, oca=r.get("oca"), ids={"parent": r["parent"], "stop": r.get("stop"), "tp": r.get("target"),
                                                     "closes": [], "adds": []},
                         triangle={"entry": mark, "tf": tf, "preset": preset}, note=r.get("warn"))
            secs = float(wait) if wait is not None else 8.0
            if not r.get("filled"):  # (the limit didn't fill in its seconds and was cancelled: no trade; a leg left
                try:
                    self._event({"id": rid}, "timing", of="entry", **T.out())
                except Exception as e:
                    log.warning("Radar trade: timing %s: %s", sym, e)
                self._update(rid, status="cancelled", closed=self.clock(),  # resting is cancelled by tick)
                             note=((r.get("warn") or "") + f" · הלימיט לא התמלא תוך {secs:g} שניות ובוטל").strip(" ·"))
                return {"ok": True, "qty": qty, "limit": limit, "filled": 0.0, "avg": None,
                        "warn": f"הלימיט לא התמלא תוך {secs:g} שניות (המחיר ברח) ובוטל: לא נפתחה עסקה",
                        "trade": self._public(self._rows("WHERE id = ?", (rid,))[0])}
            try:
                T.before()
                self._apply(sym, gw.radar_book(sym), self.clock())
                T.after("book_after")
            except Exception as e:
                log.warning("Radar trade: after the entry %s: %s", sym, e)
            try:
                self._event({"id": rid}, "timing", of="entry", **T.out())
            except Exception as e:
                log.warning("Radar trade: timing %s: %s", sym, e)
            return {"ok": True, "qty": qty, "limit": limit, "filled": r.get("filled"), "avg": r.get("avg"),
                    "warn": r.get("warn"), "trade": self._public(self._rows("WHERE id = ?", (rid,))[0])}
        finally:
            self._end(sym)

    def add(self, sym, sizing, tf="1m", preset="balanced", spring=True, limit_fn=None, wait=None, t0=None):
        from . import ibkr
        sym = str(sym or "").upper()
        T = Timer(t0)
        self._begin(sym, "הוספה")
        try:
            T.at("begun")
            now = self.clock()
            self._fresh(sym, tf, preset, spring)
            T.at("fresh")
            gw = self._gw()
            T.before()
            book = gw.radar_book(sym) if gw is not None else None
            T.after("book")
            if book is not None:
                self._apply(sym, book, now)
            T.before()
            why = self._blocked(sym, gw, book, now, "add", fresh=True)
            T.after("checks")
            if why:
                raise ValueError(why)
            row = self.open_row(sym)
            if self._working(row, book.get("legs") or []):
                raise ValueError("הוראה קודמת של העסקה עוד עובדת באינטראקטיב: לחכות שתתמלא")
            if abs(abs(float(book.get("shares") or 0)) - row["qty"]) > 1e-6:
                raise ValueError(f"בחשבון {abs(float(book.get('shares') or 0)):g} מניות ובעסקה {row['qty']:g}: לא מוסיפים עד שזה מתיישב")
            q, p = self._parity(sym)
            if not p["ok"]:
                raise ValueError(f"בדיקת מחיר מול IBKR נכשלה: {p['why']}")
            action = "BUY" if row["side"] == "long" else "SELL"
            limit = (limit_fn or ibkr.radar_limit)(action, q["bid"], q["ask"])
            qty, ref = self._size(row["side"], sizing, q, self.settings()["cap"], limit)
            if row["side"] == "short":
                T.before()
                self._shortable(gw, sym, qty)
                T.after("shortable")
                q, p = self._parity(sym)  # (1.593: the limit from the price after IBKR's lending answer)
                if not p["ok"]:
                    raise ValueError(f"בדיקת מחיר מול IBKR נכשלה: {p['why']}")
                limit = (limit_fn or ibkr.radar_limit)(action, q["bid"], q["ask"])
                qty2, ref = self._size(row["side"], sizing, q, self.settings()["cap"], limit)
                qty = min(qty, qty2)
            legs = self._legs(row, book.get("legs") or [], q)
            fix = {}
            if legs.get("stop"):
                g = legs["stop"]
                fix[g["id"]] = {"trailStopPrice": float(g["price"])} if g["kind"] == "trail" and g.get("price") else {}
            if legs.get("tp"):
                fix[legs["tp"]["id"]] = {}
            self._event(row, "add", qty=qty, ref=ref, limit=limit, bid=q["bid"], ask=q["ask"], last=q["last"], tf=tf)
            T.at("ready")
            T.before()
            try:
                r = gw.radar_add(sym, action, qty, limit, row["qty"], fix, **({"wait": float(wait)} if wait is not None else {}),
                                 **self._fast(gw, now))
            except (ibkr.OrderRefused, ibkr.NotSent) as e:
                raise ValueError(str(e))
            except Exception as e:
                raise self._unknown(sym, row, "הוספה", e)
            T.after("sent", r.get("steps"))
            row = self.open_row(sym) or row
            ids = dict(row.get("ids") or {})
            ids["adds"] = list(ids.get("adds") or []) + [r["id"]]
            self._update(row["id"], ids=ids)
            for i in r.get("resized") or []:
                self._resize_tried[i] = self.clock()
            T.before()
            self._apply(sym, gw.radar_book(sym), self.clock())
            T.after("book_after")
            try:
                self._event(row, "timing", of="add", mark=self._mark_nowait(sym, tf, preset, spring, now), **T.out())
            except Exception as e:
                log.warning("Radar trade: timing %s: %s", sym, e)
            warn = None
            if r.get("failed"):
                warn = "ההוספה התמלאה, אבל עדכון הכמות של " + ", ".join(f"#{i} ({w})" for i, w in r["failed"]) + " נכשל: ינוסה שוב"
            return {"ok": True, "qty": qty, "limit": limit, "filled": r.get("filled"), "avg": r.get("avg"), "warn": warn}
        finally:
            self._end(sym)

    def _mark_nowait(self, sym, tf, preset, spring, now):
        """(1.597) The mark near the price for the ledger, never waited for: the radar's lock busy (a chart being read),
        None. Read after the order is sent, never before it (the speed team: bookkeeping is never on an order's path)."""
        if not self.radar.lock.acquire(timeout=0.05):
            return None
        try:
            return near_mark(self.radar.chart(sym, tf, preset, spring, 0, now))
        except Exception:
            return None
        finally:
            self.radar.lock.release()

    def close(self, sym, tf="1m", preset="balanced", spring=True, t0=None):
        from . import ibkr
        sym = str(sym or "").upper()
        T = Timer(t0)
        self._begin(sym, "סגירה")
        try:
            T.at("begun")
            now = self.clock()
            gw = self._gw()
            T.before()
            book = gw.radar_book(sym) if gw is not None else None
            T.after("book")
            if book is not None:
                self._apply(sym, book, now)
            T.before()
            why = self._blocked(sym, gw, book, now, False, fresh=True, session=True)
            T.after("checks")
            if why:
                raise ValueError(why)
            row = self.open_row(sym)
            if any(g["id"] in (row.get("ids") or {}).get("closes", []) and g["status"] in LIVE for g in book.get("legs") or []):
                raise ValueError("סגירה קודמת עוד עובדת באינטראקטיב")
            qty = min(row["qty"], abs(float(book.get("shares") or 0)))
            q = self._quote(sym)
            st = self._legs(row, book.get("legs") or [], q).get("stop") or {}
            restore = {"kind": row.get("stop_kind") or "static", "pct": st.get("pct") or row.get("stop_pct"),
                       "price": st.get("price") or row.get("stop_px")}
            self._event(row, "close", qty=qty, bid=q["bid"], ask=q["ask"], last=q["last"], tf=tf)
            T.at("ready")
            T.before()
            try:
                r = gw.radar_close(sym, "SELL" if row["side"] == "long" else "BUY", qty, row.get("oca"),
                                   restore if restore["price"] else None,
                                   applied=list(row.get("execs") or []), opened=row.get("opened"))
            except (ibkr.OrderRefused, ibkr.NotSent) as e:
                raise ValueError(str(e))
            except Exception as e:
                raise self._unknown(sym, row, "סגירה", e)
            T.after("sent", r.get("steps"))
            row = self.open_row(sym) or row
            if r.get("id") is not None:
                ids = dict(row.get("ids") or {})
                ids["closes"] = list(ids.get("closes") or []) + [r["id"]]
                self._update(row["id"], ids=ids)
            T.before()
            self._apply(sym, gw.radar_book(sym), self.clock())
            T.after("book_after")
            try:
                self._event(row, "timing", of="close", mark=self._mark_nowait(sym, tf, preset, spring, now), **T.out())
            except Exception as e:
                log.warning("Radar trade: timing %s: %s", sym, e)
            # (1.582: the stop and the target are cancelled before the close is sent, never beside it: allow_flip off)
            warn = r.get("warn")
            if r.get("way") == "flat":
                warn = "הסטופ או היעד כבר סגרו את הפוזיציה באותו רגע: לא נשלחה סגירה"
            elif not warn and (r.get("filled") or 0) < (r.get("qty") or qty):
                warn = f"הסגירה עוד לא התמלאה ({r.get('filled') or 0:g}/{(r.get('qty') or qty):g})"
            return {"ok": True, "qty": r.get("qty", qty), "filled": r.get("filled"), "avg": r.get("avg"), "warn": warn,
                    "way": r.get("way")}
        finally:
            self._end(sym)

    def move(self, sym, leg, price):
        """A line dragged: the stop (static: its price; trailing: stays a trail, its percent from the price now) or the
        take-profit (its limit). {"ok", "price", "pct"}; ValueError with why when it can't (the line goes back)."""
        sym = str(sym or "").upper()
        price = float(price)
        self._begin(sym, "עדכון")
        try:
            now = self.clock()
            gw = self._gw()
            book = gw.radar_book(sym) if gw is not None else None
            why = self._blocked(sym, gw, book, now, False, fresh=True)
            if why:
                raise ValueError(why)
            row = self.open_row(sym)
            q = self._quote(sym)
            legs = self._legs(row, book.get("legs") or [], q)
            if leg == "stop":
                g = legs.get("stop")
                if not g:
                    raise ValueError("אין סטופ פעיל באינטראקטיב")
                if g["kind"] == "trail":
                    pct, start = trail_from_drag(row["side"], q["last"], price)
                    if q.get("bid") and q.get("ask") and q["last"] * pct / 100 <= q["ask"] - q["bid"]:
                        raise ValueError(f"סטופ נגרר של {pct}% קרוב מהמרווח בין ה-Bid ל-Ask")
                    r = gw.radar_modify(sym, g["id"], trailingPercent=pct, trailStopPrice=start, **self._fast(gw, now))
                    out = {"price": start, "pct": pct}
                    fields = {"stop_pct": pct, "stop_px": start}
                else:
                    p = check_stop(row["side"], price, q["last"], q["bid"], q["ask"])
                    r = gw.radar_modify(sym, g["id"], auxPrice=p, **self._fast(gw, now))
                    out = {"price": p, "pct": None}
                    fields = {"stop_px": p}
            elif leg == "tp":
                g = legs.get("tp")
                if not g:
                    raise ValueError("אין טייק פרופיט פעיל")
                p = check_tp(row["side"], price, q["last"], q["bid"], q["ask"])
                r = gw.radar_modify(sym, g["id"], lmtPrice=p, **self._fast(gw, now))
                out = {"price": p, "pct": None}
                fields = {"tp_px": p}
            else:
                raise ValueError("קו לא מוכר")
            self._event(row, "move_" + leg, ok=r.get("ok"), why=r.get("why"), last=q["last"], **out)
            if not r.get("ok"):
                raise ValueError(f"IBKR דחתה את השינוי: {r.get('why') or 'בלי הסבר'} (ההוראה נשארה כמו שהייתה)")
            self._update(row["id"], **fields)
            return dict(out, ok=True)
        finally:
            self._end(sym)

    def _floor(self, sym, side, tf, preset, spring, now):
        self._fresh(sym, tf, preset, spring)
        with self.radar.lock:
            chart = self.radar.chart(sym, tf, preset, spring, 0, now)
        q = self._quote(sym)
        return floor_stop_of(dict(chart, tf=tf), side, q.get("bid"), q.get("ask"), now)

    def floor(self, sym, tf="1m", preset="balanced", spring=True):
        """(1.576) The stop under the floor / over the ceiling, for the confirm: both sides, or the position's side with
        its stop now ("widen": the new stop farther from the price than the one resting). Reads only."""
        sym = str(sym or "").upper()
        now = self.clock()
        row = self.open_row(sym)
        sides = [row["side"]] if row and row["status"] == "open" else ["long", "short"]
        out = {s: self._floor(sym, s, tf, preset, spring, now) for s in sides}
        if row and row["status"] == "open":
            f = out[row["side"]]
            cur = row.get("stop_px")
            gw = self._gw()
            try:
                g = self._legs(row, (gw.radar_book(sym) if gw is not None else {}).get("legs") or [], self._quote(sym)).get("stop")
                cur = (g or {}).get("price") or cur
            except Exception:
                pass
            if f.get("ok") and cur:
                f["now"] = cur
                f["widen"] = f["price"] < cur if row["side"] == "long" else f["price"] > cur
            out["qty"] = row.get("qty")
        return out

    def move_floor(self, sym, ts, tf="1m", preset="balanced", spring=True):
        """(1.576) The position's stop moved to under the floor / over the ceiling the owner saw (its mark's ts: another
        mark now, refused). A static stop: that price; a trailing one starts there, its percent from the price now (out of
        bounds refused, never clamped)."""
        sym = str(sym or "").upper()
        self._begin(sym, "עדכון")
        try:
            now = self.clock()
            gw = self._gw()
            book = gw.radar_book(sym) if gw is not None else None
            why = self._blocked(sym, gw, book, now, False, fresh=True)
            if why:
                raise ValueError(why)
            row = self.open_row(sym)
            f = self._floor(sym, row["side"], tf, preset, spring, now)
            if not f.get("ok"):
                raise ValueError(f["why"])
            if ts is None or abs(float(f["mark"]["ts"]) - float(ts)) > 1e-6:
                raise ValueError("הרצפה / התקרה בגרף השתנתה מאז שנבדקה: לבדוק שוב")
            q = self._quote(sym)
            legs = self._legs(row, book.get("legs") or [], q)
            g = legs.get("stop")
            if not g:
                raise ValueError("אין סטופ פעיל באינטראקטיב")
            price = f["price"]
            if g["kind"] == "trail":
                live = q.get("last")
                if not live:
                    raise ValueError("אין מחיר חי")
                if (row["side"] == "long" and price >= live) or (row["side"] == "short" and price <= live):
                    raise ValueError("הסטופ בצד הלא נכון של המחיר")
                pct = round(abs(live - price) / live * 100, 2)
                if not STOP_MIN <= pct <= STOP_MAX:
                    raise ValueError(f"סטופ נגרר של {pct:g}% מחוץ לגבולות ({STOP_MIN:g}%-{STOP_MAX:g}%)")
                r = gw.radar_modify(sym, g["id"], trailingPercent=pct, trailStopPrice=price, **self._fast(gw, now))
                out, fields = {"price": price, "pct": pct}, {"stop_pct": pct, "stop_px": price}
            else:
                p = check_stop(row["side"], price, q["last"], q["bid"], q["ask"])
                r = gw.radar_modify(sym, g["id"], auxPrice=p, **self._fast(gw, now))
                out, fields = {"price": p, "pct": None}, {"stop_px": p}
            self._event(row, "move_stop", ok=r.get("ok"), why=r.get("why"), last=q.get("last"), floor=f["mark"], **out)
            if not r.get("ok"):
                raise ValueError(f"IBKR דחתה את השינוי: {r.get('why') or 'בלי הסבר'} (ההוראה נשארה כמו שהייתה)")
            self._update(row["id"], **fields)
            return dict(out, ok=True, mark=f["mark"])
        finally:
            self._end(sym)

    def add_tp(self, sym, pct):
        """A take-profit for a position that has none, pct percent from the price now, in the position's OCA group."""
        sym = str(sym or "").upper()
        pct = float(pct)
        if not 0.1 <= pct <= TP_MAX:
            raise ValueError("טייק פרופיט בין 0.1% ל-50%")
        self._begin(sym, "טייק פרופיט")
        try:
            now = self.clock()
            gw = self._gw()
            book = gw.radar_book(sym) if gw is not None else None
            why = self._blocked(sym, gw, book, now, False, fresh=True)
            if why:
                raise ValueError(why)
            row = self.open_row(sym)
            q = self._quote(sym)
            if self._legs(row, book.get("legs") or [], q).get("tp"):
                raise ValueError("כבר יש טייק פרופיט: לגרור את הקו שלו")
            p = check_tp(row["side"], rd_px(tp_level(row["side"], q["last"], pct)), q["last"], q["bid"], q["ask"])
            qty = min(row["qty"], abs(float(book.get("shares") or 0)))
            oid = gw.radar_place_leg(sym, "tp", "SELL" if row["side"] == "long" else "BUY", qty, p, row.get("oca"))
            ids = dict(row.get("ids") or {}, tp=oid)
            self._update(row["id"], ids=ids, tp_pct=pct, tp_px=p)
            self._event(row, "add_tp", price=p, pct=pct, order=oid)
            return {"ok": True, "price": p}
        finally:
            self._end(sym)

    def cancel_tp(self, sym):
        sym = str(sym or "").upper()
        self._begin(sym, "ביטול טייק פרופיט")
        try:
            gw = self._gw()
            book = gw.radar_book(sym) if gw is not None else None
            why = self._blocked(sym, gw, book, self.clock(), False, fresh=True)
            if why:
                raise ValueError(why)
            row = self.open_row(sym)
            g = self._legs(row, book.get("legs") or [], self._quote(sym)).get("tp")
            if not g:
                raise ValueError("אין טייק פרופיט פעיל")
            ok = gw.radar_cancel(sym, g["id"])
            self._event(row, "cancel_tp", order=g["id"], ok=ok)
            if not ok:
                raise ValueError("IBKR לא אישרה את הביטול")
            ids = dict(row.get("ids") or {})
            ids.pop("tp", None)
            self._update(row["id"], tp_px=None, tp_pct=None, ids=ids)
            warn = None
            try:  # (the stop checked still resting after it: the two share one OCA group)
                if not self._legs(row, gw.radar_book(sym).get("legs") or [], self._quote(sym)).get("stop"):
                    warn = "אחרי ביטול ה-TP אין סטופ פעיל באינטראקטיב על הפוזיציה: לבדוק"
            except Exception:
                pass
            return {"ok": True, "warn": warn}
        finally:
            self._end(sym)

    def forget(self, sym):
        """The owner lets the radar's trade in a symbol go, whatever the account shows (its shares sold in IBKR's app, a
        trade the radar lost track of): the radar's own orders still resting on it cancelled (never another program's),
        the trade written closed by the owner. The position, if any, stays in the account as it is."""
        sym = str(sym or "").upper()
        self._begin(sym, "שחרור")
        try:
            gw = self._gw()
            if gw is None:
                raise ValueError("אין חיבור ל-IBKR: אי אפשר לבטל את ההוראות של העסקה")
            now = self.clock()
            mode, acc, _ = self._mode(gw, now, fresh=True)
            row = self.open_row(sym, acc)
            if not row:
                raise ValueError("אין עסקה פתוחה של הרדאר בסימול הזה (בחשבון המחובר)")
            legs = [g for g in (gw.radar_book(sym).get("legs") or []) if g["status"] in LIVE]
            gone, left = [], []
            for g in legs:
                (gone if gw.radar_cancel(sym, g["id"]) else left).append(g["id"])
            if left:
                self._event(row, "forget_failed", cancelled=gone, left=left)
                raise ValueError(f"{len(left)} הוראות של העסקה לא אושרו כמבוטלות: לא שוחררה. לבדוק באינטראקטיב")
            self._update(row["id"], status="forgotten", closed=now,
                         note=((row.get("note") or "") + " · שוחררה ידנית").strip(" ·"))
            self._event(row, "forget", cancelled=gone)
            return {"ok": True, "cancelled": len(gone)}
        finally:
            self._end(sym)
