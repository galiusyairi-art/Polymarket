"""Interactive Brokers, through IB Gateway (its own small server: ibgw/ in this repository), for
Atlas: the simulation's trades sent as real orders to the owner's IBKR account: the paper one, or the
real one once the owner picks real money (each trade then only a small amount, live_size dollars).
It sends nothing when the account the gateway is logged into isn't the kind picked (account_problem).

Each signal of the simulation becomes one bracket: the entry the next day by the strategy's entry
order (a buy-stop over the signal day's high, a limit under its close, or at the open: limit-on-open
at the "no chasing" ceiling), good for that day only, and once it is in, a
stop and a take-profit resting at IBKR (good till cancelled), so they hold even with Atlas down. Every
minute Atlas looks at them: the fills, the stop moved with the simulation's (to the entry, then
trailing), and a sale at the next open when the simulation left on time.

The library (ib_async) is asyncio's: every call runs on one thread of its own (IbGateway.call).
"""

import asyncio
import collections
import logging
import os
import queue
import threading
import time

log = logging.getLogger("polybot")

# (1.597, the owner: "אני מצפה לפקודות במילי שניות") every call's wait in the connection's queue and its run, read only
# (?view=perf): which call waited, behind which one, and for how long. Nothing else changes.
# (1.599, S7 of the speed team: the connection's thread idle: waits this long for a call, then lets the library read the
#  socket this long; was 0.5 + 0.2 s: a call waited up to 0.2 s to start and IBKR's messages up to 0.5 s to be read)
_LATE_LOCK = threading.Lock()  # (1.604, O1: the late refusals, written on the connection's thread, read by the radar's)
IDLE_WAIT = 0.03
IDLE_READ = 0.02
POLL = 0.05  # (1.599, S6 of the speed team: the seconds between two looks at an order's state while waiting for it)
CALLS = collections.deque(maxlen=1500)  # (ts, client, name, queue_ms, run_ms, ahead, queued): the notable ones
CALL_STATS = {}  # (client, name) -> [n, queue_ms total, queue_ms max, run_ms total, run_ms max]
_LAST = threading.local()  # (the caller's own last call: radar_trade's timing of an order)
ORDER_CALLS = ("radar_enter", "radar_add", "radar_close", "radar_modify", "radar_cancel", "radar_place_leg")  # (always kept)


def _call_name(fn):
    """(a call's name: its method's, "IbGateway.radar_close.<locals>.go" -> "radar_close")"""
    parts = [x for x in (getattr(fn, "__qualname__", "") or getattr(fn, "__name__", "") or "?").split(".") if x != "<locals>"]
    while len(parts) > 1 and parts[-1] in ("go", "<lambda>", "all_", "one"):
        parts.pop()
    return parts[-1] or "?"


def last_call():
    """The last IbGateway call made on this thread: {"name", "queue_ms", "run_ms", "ahead", "queued"} (None before any)."""
    return getattr(_LAST, "call", None)


def calls_view(now=None, since=3600):
    """(the research route's ?view=perf) the calls by connection and name since the start, and the last hour's notable
    ones (a wait of 100 ms or more, a run of 500 ms or more, or an order's), newest first."""
    now = now or time.time()
    stats = [{"client": k[0], "name": k[1], "n": v[0], "queue_avg_ms": round(v[1] / v[0], 1), "queue_max_ms": round(v[2]),
              "run_avg_ms": round(v[3] / v[0], 1), "run_max_ms": round(v[4])} for k, v in list(CALL_STATS.items()) if v[0]]
    stats.sort(key=lambda g: -g["queue_max_ms"])
    rows = [{"ts": round(x[0], 3), "client": x[1], "name": x[2], "queue_ms": round(x[3]), "run_ms": round(x[4]),
             "ahead": x[5], "queued": x[6]} for x in list(CALLS) if now - x[0] <= since]
    return {"stats": stats, "notable": rows[::-1][:200]}

PAPER_PREFIX = "DU"  # IBKR's paper accounts (a real one's number has no "DU": "U1234567")
PORT = 4006  # the gateway's paper API, relayed for Fly's private network (ibgw/start.sh)
CLIENT_ID = 7
COMMAND_PORT = 7463  # IBC's command server, relayed for Fly's private network (ibgw/start.sh)


def account_problem(accounts, mode):
    """Why nothing may be sent to these accounts in this mode (None: they are the kind picked)."""
    if not accounts:
        return "IB Gateway לא החזיר חשבון: לא נשלח כלום"
    paper = all(a.startswith(PAPER_PREFIX) for a in accounts)
    real = not any(a.startswith(PAPER_PREFIX) for a in accounts)
    if mode == "live" and not real:
        return f"נבחר כסף אמיתי, אבל IB Gateway מחובר לחשבון Paper ({', '.join(accounts)}): לא נשלח כלום"
    if mode != "live" and not paper:
        return f"IB Gateway מחובר לחשבון אמיתי ({', '.join(accounts)}), ונבחר Paper: לא נשלח כלום. לכסף אמיתי בוחרים \"כסף אמיתי\" בכרטיס של אינטראקטיב"
    return None


def default_host():
    """The gateway's app on Fly's private network: this app's name with "-ibgw" (see ibgw/)."""
    if os.environ.get("IBKR_HOST"):
        return os.environ["IBKR_HOST"]
    app = os.environ.get("FLY_APP_NAME")
    return f"{app}-ibgw.internal" if app else "127.0.0.1"


def gateway_command(host, command, port=None, timeout=10):
    """A command to IBC, the program that logs the gateway in (its command server): "RECONNECTACCOUNT" (log in
    to IBKR again, as Ctrl-Alt-R: after another session, the owner's app, took the login) or "RESTART" (the
    gateway restarts with the session's own credentials, no second approval). What it answered."""
    import socket
    with socket.create_connection((host, int(port or os.environ.get("IBKR_COMMAND_PORT") or COMMAND_PORT)), timeout=timeout) as s:
        s.sendall(f"{command}\nEXIT\n".encode())
        got = b""
        try:
            while len(got) < 4000:
                part = s.recv(1000)
                if not part:
                    break
                got += part
        except socket.timeout:
            pass
    return got.decode(errors="replace").strip()


def _ok(x):
    return x is not None and x == x and 0 < x < 1e300  # (IBKR's "unset" is the largest float)


def stop_price(o, mkt, buy=False):
    """Where a stop order stands now: a trailing one's from its distance while IBKR hasn't said it yet (a stop just
    placed). A buy stop (a short's, 1.493) trails above the price, a sell stop under it."""
    trail = o.orderType.startswith("TRAIL")
    aux, tsp, pct = getattr(o, "auxPrice", None), getattr(o, "trailStopPrice", None), getattr(o, "trailingPercent", None)
    k = 1 if buy else -1
    if not trail:
        return aux if _ok(aux) else None
    if _ok(tsp):
        return tsp
    if mkt and _ok(pct):
        return mkt * (1 + k * pct / 100)
    if mkt and _ok(aux):
        return mkt + k * aux
    return None


def stop_ids(trades, prices, client_id):
    """{order id: where the stop stands now} of this client's own stop orders, either side (the mentor's records follow
    their trailing stops by it). Another program's orders are left out: their ids may be the same numbers (1.496)."""
    out = {}
    for t in trades:
        o = t.order
        if (o.orderType in ("STP", "TRAIL", "STP LMT", "TRAIL LIMIT") and getattr(o, "orderId", None)
                and getattr(o, "clientId", None) == client_id):
            at = stop_price(o, prices.get(yh(t.contract.symbol)), o.action == "BUY")
            if at is not None:
                out[o.orderId] = round(float(at), 2)
    return out


def stops_of(trades, prices, client_id=None, side="SELL"):
    """{symbol: {"price", "id", "mine", "trail", "pct"}}: the highest sell stop resting on each stock (side "BUY": the
    lowest buy stop, a short's; 1.493). A trailing one's price is where it stands now, worked out from its distance while
    IBKR hasn't said it yet (a stop just placed); "mine": placed by this client (the system can move it), not in IBKR's app."""
    out = {}
    buy = side == "BUY"
    for t in trades:
        o = t.order
        if o.action != side or o.orderType not in ("STP", "TRAIL", "STP LMT", "TRAIL LIMIT"):
            continue
        sym = yh(t.contract.symbol)
        trail = o.orderType.startswith("TRAIL")
        pct = getattr(o, "trailingPercent", None)
        price = stop_price(o, prices.get(sym), buy)
        if price is None or (sym in out and (out[sym]["price"] <= price if buy else out[sym]["price"] >= price)):
            continue
        out[sym] = {"price": round(float(price), 2), "id": getattr(o, "orderId", None),
                    "mine": client_id is not None and getattr(o, "clientId", None) == client_id,
                    "trail": trail, "pct": round(float(pct), 2) if trail and _ok(pct) else None}
    return out


def reachable(host, port, timeout=3.0):
    """Does the gateway's machine answer at all (a plain connection to its relay)? A login that waits for the owner's
    approval, or a gateway still starting, answers here and only its API stays silent: connect() then times out just as it
    does on a machine that is gone, and the two must not be taken for each other (23.11.2026)."""
    import socket
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


# (1.582, the owner 14.12.2026) Futures run in shadow only: every order on a futures contract is refused on every
# connection, whoever sends it, until the owner's explicit yes after the trial (a change of this line, reviewed).
LIVE_FUTURES_ENABLED = False
FUT_TYPES = ("FUT", "CONTFUT", "FOP")
FUT_ROLL_DAYS = 8  # (CME's equity-index roll: the second Thursday before the third-Friday expiry, 8 days before it)


def guard_futures(ib):
    """(1.582) This connection's placeOrder refuses futures (FUT, CONTFUT, FOP) while LIVE_FUTURES_ENABLED is off: the one
    door every order of ours goes through, whichever program asked."""
    if getattr(ib, "_polybot_fut_guard", False):
        return
    orig = ib.placeOrder

    def placeOrder(contract, order, _orig=orig):
        if (getattr(contract, "secType", "") or "").upper() in FUT_TYPES and not LIVE_FUTURES_ENABLED:
            log.warning("IBKR: an order on futures %s refused (shadow only)", getattr(contract, "localSymbol", "") or
                        getattr(contract, "symbol", ""))
            raise FuturesShadowOnly("חוזים עתידיים רצים בצל בלבד (LIVE_FUTURES_ENABLED כבוי): לא נשלחה הוראה")
        return _orig(contract, order)
    ib.placeOrder = placeOrder
    ib._polybot_fut_guard = True


def front_month(contracts, today, roll_days=FUT_ROLL_DAYS):
    """(1.582) The futures contract to follow among IBKR's (their contract details, or contracts): the nearest whose last
    trading day is more than roll_days ahead, so it rolls to the next one on CME's roll day (on 14.12.2026 MNQ's December
    contract, last day 18.12, is past it: March 2027, MNQH7). None if none."""
    import datetime as _dt
    rows = []
    for d in contracts or []:
        c = getattr(d, "contract", None) or d
        exp = str(getattr(c, "lastTradeDateOrContractMonth", "") or "")[:8]
        if len(exp) != 8 or not exp.isdigit():
            continue
        e = _dt.date(int(exp[:4]), int(exp[4:6]), int(exp[6:8]))
        if (e - today).days > roll_days:
            rows.append((e, c))
    rows.sort(key=lambda r: r[0])
    return rows[0][1] if rows else None


def ib_sym(symbol):
    """A stock's symbol as IBKR knows it: a class share's dash a space ("BRK-B" is "BRK B" there). Until 27.11.2026 every
    order on such a stock went to a symbol IBKR doesn't know and was refused, unseen."""
    return str(symbol).replace("-", " ")


def px(price):
    """A price on IBKR's grid for US stocks: cents from $1 up, a hundredth of a cent under it."""
    return round(float(price), 2 if price >= 1 else 4)


def trail_offset(price):
    """How far under a TRAIL LIMIT's stop (above, a short's) its limit may fill: 1% of the price, 5 cents at least
    (1.496: a market order isn't taken outside the regular session, so a trailing stop that fires there must be a limit)."""
    return max(0.05, round(float(price) * 0.01, 2))


def trail_limit(action, qty, trail_pct, stop, offset, oca=None, parent_id=None):
    """The mentor's trailing stop (1.496): IBKR's TRAIL LIMIT, trail_pct percent from the best price (SELL under a long,
    BUY above a short), starting at `stop`, its limit `offset` past the stop (IBKR puts it under a sell's stop, above a
    buy's), good till cancelled and active outside the regular session too."""
    from ib_async import Order
    o = Order(action=action, totalQuantity=qty, orderType="TRAIL LIMIT", trailingPercent=round(trail_pct, 2),
              lmtPriceOffset=round(offset, 2), tif="GTC", outsideRth=True)
    if stop:
        o.trailStopPrice = px(stop)
    if parent_id:
        o.parentId = parent_id
    if oca:
        o.ocaGroup, o.ocaType = oca, 2
    return o


def mentor_bracket(action, qty, entry, trail_pct, take_profit, stop, offset, next_id):
    """The mentor's bracket, not sent (1.496): the entry (("limit", price) for the day with outsideRth), its trailing
    stop (trail_limit) and its take-profit limit (outsideRth, good till cancelled), the two in one OCA group of type 2
    (a fill takes as many shares off the others: an exit that joins it later never sells twice). (parent, stop, target
    or None, the group's name). Never a market entry (1.510): IBKR attaches a TRAIL LIMIT only to a limit or a
    stop-limit parent ("Error 328", the gold long of 03.12.2026), so one is refused here, before it is sent."""
    from ib_async import LimitOrder
    if entry[0] != "limit" or not entry[1]:
        raise ValueError("הכניסה של המנטור חייבת להיות לימיט: לסטופ נגרר מסוג TRAIL LIMIT אינטראקטיב לא מקבלת הורה מסוג שוק (Error 328)")
    parent = LimitOrder(action, qty, px(entry[1]), tif="DAY", outsideRth=True)
    parent.orderId, parent.transmit = next_id(), False
    out = "SELL" if action == "BUY" else "BUY"
    oca = f"mentor-{parent.orderId}"
    st = trail_limit(out, qty, trail_pct, stop, offset if offset else trail_offset(stop or entry[1] or 1), oca, parent.orderId)
    st.orderId = next_id()
    target = None
    if take_profit:
        target = LimitOrder(out, qty, px(take_profit), tif="GTC", parentId=parent.orderId, ocaGroup=oca, ocaType=2,
                            outsideRth=True)
        target.orderId = next_id()
    st.transmit = not target
    if target:
        target.transmit = True
    return parent, st, target, oca


def exit_limit(action, qty, limit=None, oca=None):
    """The mentor's way out, not sent (1.496): at the market for the day, or a limit for the day that fills outside the
    regular session; in the bracket's OCA group (type 2) when given."""
    from ib_async import LimitOrder, MarketOrder
    o = MarketOrder(action, qty, tif="DAY") if limit is None else LimitOrder(action, qty, px(limit), tif="DAY", outsideRth=True)
    if oca:
        o.ocaGroup, o.ocaType = oca, 2
    return o


def ignored_rth(trade):
    """IBKR's warning 2109 on an order just placed: "Outside Regular Trading Hours" is ignored for it."""
    return any(getattr(e, "errorCode", 0) == 2109 for e in (getattr(trade, "log", None) or []))


def yh(symbol):
    """A stock's symbol from IBKR back in the form Atlas keeps it (Yahoo's): "BRK B" is "BRK-B"."""
    return str(symbol).replace(" ", "-")


HEAL_STUCK = 120  # (1.594) seconds after which a radar line still "asked again" is taken as stuck: asked anew
RADAR_BUFFER = 0.003  # (1.570) the entry's limit this far past the ask (a buy) / the bid (a sale): it fills at once


def radar_limit(action, bid, ask):
    """The trading mode's entry price: a marketable limit, RADAR_BUFFER past the ask for a buy, under the bid for a sale
    (2 cents at least). Never a market parent: IBKR attaches a trailing stop only to a limit or a stop-limit parent
    (Error 328, the mentor's gold entries of 03-04.12.2026), and the limit caps the slippage."""
    if action == "BUY":
        return px(ask + max(0.02, ask * RADAR_BUFFER))
    return px(max(0.01, bid - max(0.02, bid * RADAR_BUFFER)))


def radar_bracket(symbol, action, qty, limit, stop_kind, stop_pct, stop_price, tp_price, next_id):
    """The radar's trading mode's entry (1.570; the owner & advisor, 11.12.2026), not sent: a marketable limit for the
    day (radar_limit), BUY for a long or SELL to open a short, and its exits as IBKR's own orders resting at the broker,
    good till cancelled: the stop (a STP at stop_price, or IBKR's TRAIL stop_pct percent from the best price, starting at
    stop_price) and the take-profit limit when given, the two in one OCA group of type 2 (a fill of one takes as many
    shares off the other: never sold twice). Each carries orderRef "radar:SYM", the radar's own in IBKR's app and in its
    fills. (parent, stop, target or None, the group's name)."""
    from ib_async import LimitOrder
    if action not in ("BUY", "SELL") or qty < 1 or not limit or limit <= 0:
        raise ValueError("הוראה לא תקינה")
    parent = LimitOrder(action, qty, px(limit), tif="DAY")
    parent.orderId, parent.transmit = next_id(), False
    out = "SELL" if action == "BUY" else "BUY"
    oca = f"radar-{parent.orderId}"
    st = radar_stop(out, qty, stop_kind, stop_pct, stop_price, oca)
    st.orderId, st.parentId = next_id(), parent.orderId
    target = None
    if tp_price:
        target = LimitOrder(out, qty, px(tp_price), tif="GTC", ocaGroup=oca, ocaType=2)
        target.orderId, target.parentId = next_id(), parent.orderId
    st.transmit = target is None
    if target is not None:
        target.transmit = True
    for o in (parent, st, target):
        if o is not None:
            o.orderRef = f"radar:{symbol}"
    return parent, st, target, oca


def radar_stop(action, qty, kind, pct, price, oca=None):
    """The radar's stop, not sent: STP at `price`, or ("trail") IBKR's TRAIL `pct` percent from the best price starting
    at `price` (a percent only: no trailing amount beside it); good till cancelled, in the OCA group (type 2) when given."""
    from ib_async import Order, StopOrder
    if kind == "trail":
        o = Order(action=action, totalQuantity=qty, orderType="TRAIL", trailingPercent=round(float(pct), 2),
                  trailStopPrice=px(price), tif="GTC")
    else:
        o = StopOrder(action, qty, px(price), tif="GTC")
    if oca:
        o.ocaGroup, o.ocaType = oca, 2
    return o


class NotSent(TimeoutError):
    """(1.570) A call that never started (its caller gave up first): nothing of it reached IBKR."""


class OrderRefused(Exception):
    """IBKR refused an order just sent, or doesn't know the stock: its own reason, in the message."""


class FuturesShadowOnly(OrderRefused):
    """(1.582) An order on a futures contract while LIVE_FUTURES_ENABLED is off: never sent."""


def fill_fee(f):
    """(1.612, the owner: "יש הבדל בין הP&L במערכת שלי - שהיא הנכונה - לבין אטלס") IBKR's commission of a fill, in
    dollars, once IBKR's commission report of that very execution has come (it comes a moment after the fill); None
    until then. Never a guess."""
    cr = getattr(f, "commissionReport", None)
    e = getattr(f, "execution", None)
    if cr is None or e is None or not getattr(cr, "execId", "") or cr.execId != getattr(e, "execId", None):
        return None
    try:
        c = float(cr.commission)
    except (TypeError, ValueError):
        return None
    return round(c, 4) if 0 <= c < 1e6 else None  # (IBKR's "unset" is 1.79e308)


class IbGateway:
    """The calls to IB Gateway. Each returns plain values (no library objects leave this class)."""
    client_id = CLIENT_ID  # (each instance's own, set in __init__)

    def __init__(self, host=None, port=None, client_id=CLIENT_ID):
        self.host = host or default_host()
        self.port = int(port or os.environ.get("IBKR_PORT") or PORT)
        self.client_id = client_id
        self._q = queue.Queue()
        self._box_lock = threading.Lock()
        self._thread = None
        self._running = None  # (the name of the call the connection's thread runs now: 1.597's timing)
        self.ib = None
        self._pnl = set()  # accounts whose daily profit IBKR streams to us (reqPnL)
        self._pnl_single = set()  # (account, contract) whose own daily profit IBKR streams to us (reqPnLSingle)
        self._live = {}  # symbol -> {"ticker", "bars", "used"}: the prices IBKR streams to us (quote())

    # ---------- the library's own thread ----------
    def _run(self):
        asyncio.set_event_loop(asyncio.new_event_loop())
        from ib_async import IB
        self.ib = IB()
        self._hook_echo(self.ib)
        guard_futures(self.ib)  # (1.582: futures in shadow only, on every connection)
        while True:
            try:
                fn, box = self._q.get(timeout=IDLE_WAIT)
            except queue.Empty:
                try:
                    if self.ib.isConnected():
                        self.ib.sleep(IDLE_READ)  # (lets the library take in what IBKR sent: fills, order states)
                    self._check_watch()  # (1.604, O1: a change done on its echo, still watched)
                except Exception:
                    pass
                continue
            with self._box_lock:
                if box.get("abandoned"):  # (its caller gave up on it: never run late, 27.11.2026)
                    box["done"].set()
                    continue
                box["started"].set()
            box["t0"] = time.perf_counter()
            self._running = box.get("name")
            try:
                if self.ib.isConnected():  # (1.599, S7: what IBKR sent meanwhile taken in first: the call reads it fresh)
                    self.ib.sleep(0)
            except Exception:
                pass
            try:
                box["result"] = fn(self.ib)
            except Exception as e:
                box["error"] = e
            box["t1"] = time.perf_counter()
            self._running = None
            box["done"].set()
            try:
                self._check_watch()  # (1.604: also between calls, never starved by a busy queue)
            except Exception:
                pass

    def call(self, fn, timeout=40, queued=None):
        """fn(ib) run on the connection's own thread, its answer. queued (1.570, the radar's orders): the seconds it may
        wait behind other calls before it starts; not started by then it never runs (NotSent: nothing reached IBKR), and
        `timeout` counts from its start (a TimeoutError after that: what reached IBKR isn't known)."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="ibkr")
            self._thread.start()
        box = {"done": threading.Event(), "started": threading.Event(), "name": _call_name(fn), "put": time.perf_counter(),
               "ahead": self._running, "queued": self._q.qsize()}
        self._q.put((fn, box))
        try:
            return self._wait(box, timeout, queued)
        finally:
            self._timed(box)

    def _timed(self, box):
        """(1.597) the call's queue wait and run kept for ?view=perf and for its caller; never raises."""
        try:
            put, t0, t1 = box.get("put"), box.get("t0"), box.get("t1")
            if put is None:
                return
            end = time.perf_counter()
            q_ms = ((t0 if t0 is not None else end) - put) * 1000
            r_ms = ((t1 if t1 is not None else end) - t0) * 1000 if t0 is not None else 0.0
            name = box.get("name") or "?"
            rec = {"name": name, "queue_ms": round(q_ms, 1), "run_ms": round(r_ms, 1), "ahead": box.get("ahead"),
                   "queued": box.get("queued"), "started": t0 is not None}
            _LAST.call = rec
            g = CALL_STATS.setdefault((self.client_id, name), [0, 0.0, 0.0, 0.0, 0.0])
            g[0] += 1
            g[1] += q_ms
            g[2] = max(g[2], q_ms)
            g[3] += r_ms
            g[4] = max(g[4], r_ms)
            if q_ms >= 100 or r_ms >= 500 or name in ORDER_CALLS:
                CALLS.append((time.time(), self.client_id, name, q_ms, r_ms, box.get("ahead"), box.get("queued")))
        except Exception:
            pass

    def _wait(self, box, timeout, queued):
        if queued is not None:
            box["started"].wait(queued)
            with self._box_lock:
                if not box["started"].is_set():
                    box["abandoned"] = True
                    raise NotSent("IB Gateway was busy: the order wasn't sent")
        if not box["done"].wait(timeout):
            with self._box_lock:
                box["abandoned"] = True
            raise TimeoutError("IB Gateway didn't answer")
        if "error" in box:
            raise box["error"]
        return box.get("result")

    # ---------- the calls ----------
    def connect(self):
        """The accounts this login manages (connecting first when needed)."""
        def go(ib):
            if not ib.isConnected():
                ib.connect(self.host, self.port, clientId=self.client_id, timeout=20)
                # (a new connection streams nothing that was asked of the old one: the day's profit is asked again. Until
                #  27.11.2026 it wasn't, and after the gateway's daily restart the account's "today" stayed empty, the
                #  page counting it from prices instead of IBKR's own figure)
                self._pnl.clear()
                self._pnl_single.clear()
                self._live = {}  # (the prices and the minutes streamed to the old connection: asked again when wanted)
                self._follow = {}
                self._radar = {}
                self._fut = {}  # (1.582)
                self._disc = {}  # (1.584)
            return list(ib.managedAccounts())
        return self.call(go)

    def connected(self):
        return bool(self.ib and self.ib.isConnected())

    def close(self):
        """Let this connection go (a stuck one too: its thread is left to end by itself)."""
        def go(ib):
            ib.disconnect()
        try:
            if self._thread is not None:
                self.call(go, timeout=5)
        except Exception:
            pass

    def place_bracket(self, symbol, qty, limit, target, stop, entry=None, trail=None):
        """The next day's entry with the stop and the take-profit (None: no target) as its children.
        entry: None at the open (limit-on-open at `limit`, the no-chasing ceiling, or market-on-open);
        ("stop", price): a buy-stop for the day (limit at the ceiling); ("limit", price): a limit for
        the day; ("market", None): at the market now (the owner's own, during the session).
        trail: the stop as IBKR's own trailing stop (the owner's rule: it rises with the price, tick by
        tick at the broker, even with Atlas down), this many dollars under the best price, starting at
        `stop`. {"parent", "target", "stop"}: order ids."""
        def go(ib):
            from ib_async import LimitOrder, MarketOrder, Order, Stock, StopLimitOrder, StopOrder
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            if entry and entry[0] == "stop":
                parent = StopLimitOrder("BUY", qty, round(limit or entry[1] * 1.02, 2), round(entry[1], 2), tif="DAY")
            elif entry and entry[0] == "limit":
                parent = LimitOrder("BUY", qty, round(entry[1], 2), tif="DAY")
            elif entry and entry[0] == "market":
                parent = MarketOrder("BUY", qty, tif="DAY")
            else:
                parent = (LimitOrder("BUY", qty, round(limit, 2), tif="OPG") if limit else MarketOrder("BUY", qty, tif="OPG"))
            parent.orderId, parent.transmit = ib.client.getReqId(), False
            kids = []
            if target:
                kids.append(LimitOrder("SELL", qty, round(target, 2), tif="GTC", orderId=ib.client.getReqId(),
                                       parentId=parent.orderId, transmit=False))
            if trail:
                kids.append(Order(action="SELL", totalQuantity=qty, orderType="TRAIL", auxPrice=round(trail, 2),
                                  trailStopPrice=round(stop, 2), tif="GTC", orderId=ib.client.getReqId(),
                                  parentId=parent.orderId, transmit=True))
            else:
                kids.append(StopOrder("SELL", qty, round(stop, 2), tif="GTC", orderId=ib.client.getReqId(),
                                      parentId=parent.orderId, transmit=True))
            if not getattr(c, "conId", 0):  # (not a stock IBKR knows by this symbol: an order on it goes nowhere)
                raise OrderRefused(f"אינטראקטיב לא מצא מניה בסימול {symbol}")
            parent.orderRef = kids[0].orderRef = kids[-1].orderRef = f"atlas:{symbol}"  # (seen as Atlas' in IBKR's own app)
            trades = [ib.placeOrder(c, o) for o in [parent, *kids]]
            # (IBKR's answer, as the owner's own ticket waits for it: until 27.11.2026 a refused entry was taken as
            #  "sent" and, when its day was over, told as "not filled till the close")
            got = self.await_answer(ib, trades, ["הכניסה"] + (["היעד"] if target else []) + ["הסטופ"])
            return {"parent": parent.orderId, "target": kids[0].orderId if target else None, "stop": kids[-1].orderId, **got}
        return self.call(go)

    def orders(self):
        """{order id: {"status", "filled", "avg_price"}} of every order IBKR knows of this session."""
        def go(ib):
            return {t.order.orderId: {"status": t.orderStatus.status, "filled": float(t.orderStatus.filled or 0),
                                      "avg_price": float(t.orderStatus.avgFillPrice or 0),
                                      # (IBKR's own last word on it: why it was refused, when it was)
                                      "why": next((e.message for e in reversed(t.log or []) if getattr(e, "message", "")), "")}
                    for t in ib.trades()}
        return self.call(go)

    @staticmethod
    def _all_orders(ib):
        """Every open order in the account, the ones placed in IBKR's own app (or another program) too: this client's own
        list holds only its own (the owner, 09.11.2026: the trailing stop he put on his own buy in the app, unseen)."""
        try:
            got = ib.reqAllOpenOrders()
        except Exception as e:
            log.warning("IBKR all open orders: %s", e)
            got = []
        seen, out = set(), []
        for t in list(got) + list(ib.openTrades()):
            o = t.order
            k = (getattr(o, "permId", None) or None, getattr(o, "clientId", None), getattr(o, "orderId", None), id(o) if not getattr(o, "orderId", None) else 0)
            if k in seen:
                continue
            seen.add(k)
            out.append(t)
        return out

    def fills(self):
        """{order id: (shares, average price)} of today's executions of this client's orders in the account (they outlast
        a reconnect, its list of orders doesn't): whether an entry order filled, by its own fills only. Buys and sells: a
        short's entry is a sale (the mentor's, 1.493; until then only buys were read, and a short entry IBKR forgot across a
        reconnect would have been taken as never filled). Keyed by the order: an exit's fill is never an entry's."""
        def go(ib):
            out = {}
            for f in ib.reqExecutions():
                e = f.execution
                if e.side not in ("BOT", "SLD") or (e.clientId and e.clientId != self.client_id):
                    continue
                sh, px = out.get(e.orderId, (0.0, 0.0))
                n = float(e.shares)
                out[e.orderId] = (sh + n, (px * sh + float(e.price) * n) / (sh + n))
            return out
        return self.call(go)

    def sells(self, side="SLD", only=None):
        """{symbol: (shares, average price)} of today's sales in the account, by any program or IBKR's own app: the price an
        open trade of Atlas's went out at when its own order's fill was never read (atlas._gone). side "BOT": the buys,
        a short's way out (1.493). only (1.512): just these order ids' (a trade's own stop / target / exit: the day's
        average of every sale in the stock was another trade's price too)."""
        if only:  # (1.556: an order's ids carry IBKR's answer too, "status" / "note" text, since 1.413: only the numbers)
            only = {int(i) for i in only if isinstance(i, int) and not isinstance(i, bool) or str(i).strip().isdigit()}
        else:
            only = None

        def go(ib):
            out = {}
            for f in ib.reqExecutions():
                e = f.execution
                if e.side != side or (only is not None and (int(getattr(e, "orderId", 0) or 0) not in only
                                                             or getattr(e, "clientId", 0) not in (self.client_id, 0, None))):
                    continue
                sym = yh(f.contract.symbol)
                sh, px = out.get(sym, (0.0, 0.0))
                n = float(e.shares)
                out[sym] = (sh + n, (px * sh + float(e.price) * n) / (sh + n))
            return out
        return self.call(go)

    def account(self):
        """The account as IBKR counts it, in dollars: its value (net liquidation), cash, today's profit /
        loss (IBKR's own, realized and not), and each position with its price now, value, profit and the
        stop resting on it (the price of its sell stop: a trailing one's where it stands now)."""
        def go(ib):
            acct = (ib.managedAccounts() or [""])[0]
            vals = [v for v in ib.accountValues(acct) if not v.account or v.account == acct]
            base = next((v.currency for v in vals if v.tag == "NetLiquidation"), "USD")

            def num(tag, currency=None):
                for v in vals:
                    if v.tag == tag and v.currency == (currency or base):
                        try:
                            return float(v.value)
                        except (TypeError, ValueError):
                            return None
                return None
            # (an account kept in another currency: its figures in dollars, at IBKR's own rate)
            rate = 1.0 if base == "USD" else (num("ExchangeRate", "USD") or 1.0)
            usd = lambda x: None if x is None else x / rate if base != "USD" else x
            if acct and acct not in self._pnl:  # (IBKR's figure for today: asked once, then it streams)
                ib.reqPnL(acct)
                self._pnl.add(acct)
                ib.sleep(1)
            pnl = next((p for p in ib.pnl(acct)), None)
            if pnl is None and acct in self._pnl:  # (asked, and nothing streams: asked again, once a read)
                try:
                    ib.cancelPnL(acct)
                except Exception:
                    pass
                ib.reqPnL(acct)
                ib.sleep(1)
                pnl = next((p for p in ib.pnl(acct)), None)
            fig = lambda name: (None if pnl is None or getattr(pnl, name, None) is None or getattr(pnl, name) != getattr(pnl, name)
                                else usd(float(getattr(pnl, name))))
            items = [p for p in ib.portfolio(acct) if p.position]
            every, mkts = self._all_orders(ib), {yh(p.contract.symbol): float(p.marketPrice) for p in items}
            stops = stops_of(every, mkts, self.client_id)
            # (a short's stop is a buy above the price: the mentor's shorts, 1.493; and every stop by its order id, so the
            #  record of a trailing one follows where IBKR has it now)
            buy_stops = stops_of(every, mkts, self.client_id, side="BUY")
            by_id = stop_ids(every, mkts, self.client_id)
            # (each position's own profit today, IBKR's: a stock bought today counts from its buy, not from yesterday's
            # close; the owner, 09.11.2026: his NVDA bought this morning showed -$750 for the day, IBKR +$40)
            new = False
            for p in items:
                cid = getattr(p.contract, "conId", None)
                if acct and cid and (acct, cid) not in self._pnl_single:
                    try:
                        ib.reqPnLSingle(acct, "", cid)
                        self._pnl_single.add((acct, cid))
                        new = True
                    except Exception as e:
                        log.warning("IBKR position P&L: %s", e)
            if new:
                ib.sleep(1)
            daily = {}
            try:
                for x in ib.pnlSingle(acct):
                    v = getattr(x, "dailyPnL", None)
                    if v is not None and v == v and abs(v) < 1e300:
                        daily[x.conId] = usd(float(v))
            except Exception:
                pass
            positions = [{"symbol": yh(p.contract.symbol), "shares": float(p.position), "avg_cost": float(p.averageCost),
                          "price": float(p.marketPrice), "value": float(p.marketValue), "unrealized": float(p.unrealizedPNL),
                          "stop": ((stops if p.position > 0 else buy_stops).get(yh(p.contract.symbol)) or {}).get("price"),
                          "daily": daily.get(getattr(p.contract, "conId", None)),
                          "stop_order": (stops if p.position > 0 else buy_stops).get(yh(p.contract.symbol))} for p in items]
            return {"account": acct, "currency": base, "net_liq": usd(num("NetLiquidation")),
                    "cash": usd(num("TotalCashValue")), "buying_power": usd(num("BuyingPower")),
                    "daily": fig("dailyPnL"), "realized": fig("realizedPnL"), "unrealized": fig("unrealizedPnL"),
                    "positions": positions, "stops": by_id}
        return self.call(go)

    QUOTE_LINES = 40  # symbols streamed at once (IBKR allows 100 lines; the least used is dropped)
    QUOTE_IDLE = 900  # seconds unasked before a symbol's stream is dropped
    QUOTE_STALE = 180  # seconds: a price IBKR hasn't moved in this long, with the market open, isn't "now"

    def quote(self, symbol, now=None):
        """The price now and today's 5-minute bars, in real time, as Atlas' Yahoo reading has them:
        {"price", "ts", "bars": [(ts, o, h, l, c)], "source": "ibkr"}; None when IBKR has no real-time
        price for it (no subscription, or not yet arrived). Streamed: the first ask subscribes it (its
        price and its bars kept up to date by IBKR from then on), the next ones only read."""
        import math
        import time as _t
        now = now or _t.time()

        def go(ib):
            from ib_async import Stock
            s = self._live.get(symbol)
            if s is None:
                if len(self._live) >= self.QUOTE_LINES:
                    self._drop(ib, min(self._live, key=lambda k: self._live[k]["used"]))
                ib.reqMarketDataType(1)  # (real time only: a delayed price is Yahoo's job)
                c = Stock(ib_sym(symbol), "SMART", "USD")
                ib.qualifyContracts(c)
                s = self._live[symbol] = {"contract": c, "ticker": ib.reqMktData(c, "", False, False), "bars": None, "used": now}
                try:
                    s["bars"] = ib.reqHistoricalData(c, "", "1 D", "5 mins", "TRADES", True, 2, keepUpToDate=True, timeout=15)
                except Exception as e:
                    log.warning("IBKR bars %s: %s", symbol, e)
                ib.sleep(1.5)
            s["used"] = now
            for k in [k for k, v in self._live.items() if now - v["used"] > self.QUOTE_IDLE]:
                self._drop(ib, k)
            t = s["ticker"]
            price = t.marketPrice()
            if price is None or math.isnan(price) or price <= 0 or t.marketDataType not in (1, 2):
                return None
            at = t.time.timestamp() if t.time else None
            if at and now - at > self.QUOTE_STALE:
                return None  # (no tick in minutes: not a price of now)
            bars = [(b.date.timestamp(), float(b.open), float(b.high), float(b.low), float(b.close))
                    for b in (s["bars"] or []) if hasattr(b.date, "timestamp")]
            prev = getattr(t, "close", None)  # (yesterday's close)
            prev = prev if prev and not math.isnan(prev) and prev > 0 else None
            # (the best bid and offer: the mentor's marketable limits outside the session, 1.493)
            side = lambda v: float(v) if v is not None and not math.isnan(v) and v > 0 else None
            return {"price": float(price), "ts": at or now, "bars": bars, "source": "ibkr", "prev_close": prev,
                    "bid": side(getattr(t, "bid", None)), "ask": side(getattr(t, "ask", None)), "last": side(getattr(t, "last", None))}
        return self.call(go, timeout=25)

    def shortable(self, symbol):
        """(1.527) Whether IBKR lends the stock for a short now: {"tick": its shortable tick (generic tick 236: above 2.5
        easy to borrow, 1.5-2.5 hard, below 1.5 not available), "shares": the shares it has to lend (or None)}; None when
        IBKR said nothing in a few seconds. (The chaos review: never a second reqMktData on the quote line's contract:
        ib_async keeps one Ticker a contract, so a second request took over the quote line's and its cancel ended the
        line's stream, and a value from before could be read as now's. A request of its own instead, on its own request
        id and a Ticker of its own, so whatever it reads arrived after this call began; cancelled by that id only. IBKR
        takes no generic tick on a snapshot (error 321): a stream, a few seconds.)"""
        import math

        def go(ib):
            from ib_async import Stock, Ticker
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            w = ib.wrapper
            t = Ticker(contract=c, defaults=w.defaults)  # (its own: nan until IBKR answers this request)
            rid = ib.client.getReqId()
            w.reqId2Ticker[rid] = t
            try:
                ib.client.reqMktData(rid, c, "236", False, False, [])
                for _ in range(int(4.0 / POLL)):  # (1.599, S6: looked at every 50 ms, the same 4 seconds in all)
                    ib.sleep(POLL)
                    v = getattr(t, "shortableShares", None)
                    tick = getattr(t, "shortable", None)
                    if tick is not None and not math.isnan(tick):
                        sh = v if v is not None and not math.isnan(v) else None
                        return {"tick": float(tick), "shares": sh}
                return None
            finally:
                try:
                    ib.client.cancelMktData(rid)
                except Exception:
                    pass
                w.reqId2Ticker.pop(rid, None)
        return self.call(go, timeout=15)

    # ---------- the live lab (livelab.py): the market's scanner, many bars at once, minutes followed ----------
    def scanner(self, code, rows=50, above_price=10.0, above_volume=None):
        """IBKR's own market scanner (its servers scan every US stock): the symbols of `code` (HOT_BY_VOLUME,
        TOP_PERC_GAIN, MOST_ACTIVE...), best first."""
        def go(ib):
            from ib_async import ScannerSubscription
            sub = ScannerSubscription(instrument="STK", locationCode="STK.US.MAJOR", scanCode=code,
                                      numberOfRows=rows, abovePrice=above_price)
            if above_volume:
                sub.aboveVolume = int(above_volume)
            out = []
            for r in ib.reqScannerData(sub):
                sym = yh(r.contractDetails.contract.symbol)
                if sym and sym not in out and r.contractDetails.contract.secType == "STK":
                    out.append(sym)
            return out
        return self.call(go, timeout=60)

    def bars_many(self, symbols, duration, size, limit=20):
        """Many symbols' bars at once (the regular session's, consolidated): {symbol: [(ts, o, h, l, c, v)]};
        a symbol IBKR has nothing for is left out. limit: requests at a time."""
        def go(ib):
            from ib_async import Stock

            async def all_():
                gate = asyncio.Semaphore(limit)
                out = {}

                async def one(sym):
                    async with gate:
                        try:
                            c = Stock(ib_sym(sym), "SMART", "USD")
                            await ib.qualifyContractsAsync(c)
                            bars = await ib.reqHistoricalDataAsync(c, "", duration, size, "TRADES", True, 2, timeout=30)
                            got = [(b.date.timestamp(), float(b.open), float(b.high), float(b.low), float(b.close), float(b.volume or 0))
                                   for b in bars or [] if hasattr(b.date, "timestamp")]
                            if got:
                                out[sym] = got
                        except Exception as e:
                            log.warning("IBKR bars %s: %s", sym, e)
                await asyncio.gather(*(one(s) for s in symbols))
                return out
            return ib.run(all_())
        return self.call(go, timeout=240)

    def bars_day(self, symbols, day, limit=4):
        """One past session's 1-minute bars of these symbols, its regular hours (the history's backfill, backfill.py):
        ({symbol: [(ts, o, h, l, c, v)]}, {symbol: the error}). day: "YYYY-MM-DD"."""
        def go(ib):
            from ib_async import Stock
            end = day.replace("-", "") + " 16:00:00 US/Eastern"

            async def all_():
                gate = asyncio.Semaphore(limit)
                out, errors = {}, {}

                async def one(sym):
                    async with gate:
                        try:
                            c = Stock(ib_sym(sym), "SMART", "USD")
                            await ib.qualifyContractsAsync(c)
                            bars = await ib.reqHistoricalDataAsync(c, end, "1 D", "1 min", "TRADES", True, 2, timeout=60)
                            got = [(int(b.date.timestamp()), float(b.open), float(b.high), float(b.low), float(b.close), float(b.volume or 0))
                                   for b in bars or [] if hasattr(b.date, "timestamp")]
                            if got:
                                out[sym] = got
                            else:
                                errors[sym] = "אין נתונים"
                        except Exception as e:
                            errors[sym] = f"{type(e).__name__}: {e}"[:160]
                said = []  # (IBKR's own words when it has nothing: a missing permission, a pacing limit...)
                hook = lambda reqId, code, msg, *a: said.append(f"{code}: {msg}"[:200]) if code not in (2104, 2106, 2158, 2107, 2108) else None
                ib.errorEvent += hook
                try:
                    await asyncio.gather(*(one(s) for s in symbols))
                finally:
                    ib.errorEvent -= hook
                if said:
                    errors["_ibkr"] = said[-1]
                return out, errors
            return ib.run(all_())
        return self.call(go, timeout=900)

    def follow(self, symbols):
        """Today's 1-minute bars of these symbols kept up to date by IBKR (the others stop): what followed()
        reads."""
        def go(ib):
            from ib_async import Stock
            self._follow = getattr(self, "_follow", {})
            for sym in [s for s in self._follow if s not in symbols]:
                try:
                    ib.cancelHistoricalData(self._follow.pop(sym))
                except Exception:
                    pass
            for sym in symbols:
                if sym in self._follow:
                    continue
                try:
                    c = Stock(ib_sym(sym), "SMART", "USD")
                    ib.qualifyContracts(c)
                    self._follow[sym] = ib.reqHistoricalData(c, "", "1 D", "1 min", "TRADES", True, 2, keepUpToDate=True, timeout=30)
                except Exception as e:
                    log.warning("IBKR follow %s: %s", sym, e)
            return sorted(self._follow)
        return self.call(go, timeout=180)

    def followed(self):
        """{symbol: [(ts, o, h, l, c, v)]}: the followed symbols' bars so far (the last one still forming)."""
        def go(ib):
            return {sym: [(b.date.timestamp(), float(b.open), float(b.high), float(b.low), float(b.close), float(b.volume or 0))
                          for b in bars if hasattr(b.date, "timestamp")] for sym, bars in getattr(self, "_follow", {}).items()}
        return self.call(go, timeout=20)

    # ---------- the radar's minutes (radar.py: the Big 4 tab's floors and ceilings; read only, nothing is sent) ----------
    def radar_follow(self, symbols, rth=True, again=()):
        """Today's 1-minute bars of these symbols kept up to date by IBKR as they trade, on lines of their own (not the
        live lab's follow()); the others are let go. rth False: the pre-market and after-hours too. When each one's bars
        last moved is kept (radar_bars), and IBKR's own words when it refuses one (a missing market-data permission).
        again (1.594): followed symbols whose minutes IBKR dropped (a request timed out, so cancelled: error 162 "query
        cancelled", or bars that stopped while trades print): their bars asked again on the connection's own loop,
        never waited for here (the connection's thread never held up: the orders queue behind it)."""
        def heal(ib, R, sym, x, first=False):
            import asyncio
            import time as _t
            if not first:
                try:
                    ib.cancelHistoricalData(x["bars"])
                except Exception:
                    pass
            asking = "IBKR: הדקות של היום נטענות" if first else "IBKR: הדקות נשאלות שוב"
            x.update(healing=True, since=_t.time(), error=asking)  # (IBKR's own words, when it refuses, replace it)

            async def fetch():
                try:
                    bars = await ib.reqHistoricalDataAsync(x["contract"], "", "1 D", "1 min", "TRADES", rth, 2,
                                                           keepUpToDate=True, timeout=60)
                except BaseException as e:  # (a cancelled task too: never left "asking" for good)
                    x.update(error=x.get("error") if x.get("error") != asking else f"{type(e).__name__}: {e}"[:200])
                    if not isinstance(e, Exception):
                        raise
                    return
                finally:
                    x["healing"] = False
                if R.get((sym, rth)) is not x:  # (let go meanwhile)
                    try:
                        ib.cancelHistoricalData(bars)
                    except Exception:
                        pass
                    return
                if not len(bars):  # (refused: IBKR's words kept; else timed out, ib_async cancelled it)
                    if x.get("error") == asking:
                        x["error"] = "IBKR לא החזירה את הדקות תוך 60 שניות (תישאל שוב)"
                    return
                bars.updateEvent += (lambda *a, x=x: x.update(at=_t.time()))
                x.update(bars=bars, error=None, since=_t.time(), at=_t.time())
            x["heal_task"] = asyncio.ensure_future(fetch())  # (kept: a task nobody holds may be collected mid-run)

        def asking(x):
            import time as _t
            return bool(x.get("healing")) and _t.time() - (x.get("since") or 0) < HEAL_STUCK

        def go(ib):
            from ib_async import Stock
            import time as _t
            R = self._radar = getattr(self, "_radar", {})
            if not getattr(self, "_radar_hooked", False):
                def said(reqId, code, msg, *a):
                    contract = a[0] if a else None
                    for k, x in list(getattr(self, "_radar", {}).items()):
                        # (1.594: while asked again, the new request's words too: matched by its contract)
                        mine = getattr(x["bars"], "reqId", None) == reqId or (
                            x.get("healing") and contract is not None and contract is x.get("contract"))
                        if mine and code not in (2104, 2106, 2158, 2107, 2108):
                            x["error"] = f"{code}: {msg}"[:200]
                ib.errorEvent += said
                self._radar_hooked = True
            for key in [k for k in R if k[0] not in symbols or k[1] != rth]:
                x = R.pop(key)
                try:
                    ib.cancelHistoricalData(x["bars"])
                    if x.get("contract") is not None:
                        ib.cancelMktData(x["contract"])
                except Exception:
                    pass
            for sym in symbols:
                if (sym, rth) in R:
                    continue
                try:
                    c = Stock(ib_sym(sym), "SMART", "USD")
                    ib.qualifyContracts(c)
                    # (1.600, S1 of the speed team: today's minutes asked on the connection's own loop, never waited for
                    #  here: the first ask after a deploy held this thread 91-135 s, the orders' queue behind it (NotSent).
                    #  Until they come the symbol is "healing": its chart pending, the robot enters nothing on it)
                    x = R[(sym, rth)] = {"bars": [], "at": _t.time(), "error": None, "since": _t.time(), "contract": c, "ticker": None}
                    # (the trades as they print: IBKR's bars move only every 20-30 seconds; the last trade moves the
                    #  forming minute every few seconds. Real time only: a delayed price is never taken for live)
                    ib.reqMarketDataType(1)
                    x["ticker"] = ib.reqMktData(c, "", False, False)
                    heal(ib, R, sym, x, first=True)
                except Exception as e:
                    log.warning("IBKR radar %s: %s", sym, e)
            for sym in again or ():
                x = R.get((sym, rth))
                if x is not None and x.get("contract") is not None and not asking(x):
                    log.warning("IBKR radar %s: its minutes asked again (%s)", sym, x.get("error") or "stopped")
                    heal(ib, R, sym, x)
            return sorted(k[0] for k in R)
        return self.call(go, timeout=180)

    def radar_bars(self):
        """{symbol: {"bars": [(ts, o, h, l, c, v)] (the last one still forming), "at": when they or the last trade last
        moved, "since", "error", "last": the last trade's price (real time only), "last_at": when it printed}}."""
        def go(ib):
            import math

            def tick(t):
                """(the last trade's price and when it printed, when IBKR streams it in real time; else (None, None))"""
                if t is None or getattr(t, "marketDataType", None) != 1:
                    return None, None
                p = t.last if t.last is not None and not math.isnan(t.last) and t.last > 0 else None
                return p, (t.time.timestamp() if p and t.time else None)

            def printed(t, at):
                """(1.599, S10 of the speed team) when the last trade printed: IBKR's own time of it (tick 45); t.time moves on
                every bid / ask too, so a quote alone opened a new minute at an old price. None from IBKR: as before."""
                lt = getattr(t, "lastTimestamp", None) if t is not None else None
                try:
                    return lt.timestamp() if lt is not None and at else at
                except Exception:
                    return at

            def side(t, k):
                """(the best bid or ask now, real time only: IBKR's NBBO, the trading mode's prices; 1.570)"""
                if t is None or getattr(t, "marketDataType", None) != 1:
                    return None
                v = getattr(t, k, None)
                return float(v) if v is not None and not math.isnan(v) and v > 0 else None
            out = {}
            _now = __import__("time").time()
            for k, x in getattr(self, "_radar", {}).items():
                t = x.get("ticker")
                last, at = tick(t)
                out[k[0]] = {"bars": [(int(b.date.timestamp()), float(b.open), float(b.high), float(b.low), float(b.close),
                                       float(b.volume or 0)) for b in x["bars"] if hasattr(b.date, "timestamp")],
                             "at": max(x["at"], at or 0), "since": x["since"], "error": x["error"], "last": last,
                             "last_at": printed(t, at),
                             "healing": bool(x.get("healing")) and _now - (x.get("since") or 0) < HEAL_STUCK,
                             # (1.594, the chaos review: the last TRADE's time (tick 45); t.time moves on every bid / ask)
                             "trade_at": (t.lastTimestamp.timestamp() if t is not None and getattr(t, "marketDataType", None) == 1
                                          and getattr(t, "lastTimestamp", None) is not None else None),
                             "bid": side(t, "bid"), "ask": side(t, "ask"),
                             "quote_at": t.time.timestamp() if t is not None and getattr(t, "time", None) and side(t, "bid") else None}
            return out
        return self.call(go, timeout=20)

    def fut_follow(self, roots, today=None):
        """(1.582) The front contract of each futures root ((symbol, exchange), e.g. ("MNQ", "CME")) followed on this
        connection: its 1-minute bars kept up to date by IBKR at all hours, and its Level 1 quote (real time only). The
        front is found again each time this is called (front_month: it rolls by itself on CME's roll day: the old
        contract let go, the new one followed). Data only: nothing here can place an order. {root: {"local", "expiry",
        "conId"} or {"error"}}."""
        def go(ib):
            from ib_async import Future, util
            import datetime as _dt
            import time as _t
            F = self._fut = getattr(self, "_fut", {})
            E = self._fut_said = getattr(self, "_fut_said", {})  # reqId -> IBKR's words (a refused request's why)
            if not getattr(self, "_fut_hooked", False):
                def said(reqId, code, msg, contract=None, *a):
                    if code in (2104, 2106, 2158, 2107, 2108, 2119):
                        return
                    E[reqId] = f"{code}: {msg}"[:200]
                    while len(E) > 50:
                        E.pop(next(iter(E)))
                    for x in list(getattr(self, "_fut", {}).values()):
                        if getattr(x["bars"], "reqId", None) == reqId or (
                                contract is not None and getattr(contract, "conId", None) == x["conId"]):
                            x["error"], x["error_at"] = f"{code}: {msg}"[:200], _t.time()
                ib.errorEvent += said
                self._fut_hooked = True
            day = today or _dt.datetime.now(_dt.timezone.utc).date()
            out = {}
            for sym, exch in roots:
                try:
                    found = util.run(asyncio.wait_for(ib.reqContractDetailsAsync(Future(sym, exchange=exch, currency="USD")), 10))
                    c = front_month(found, day)
                    if c is None:
                        out[sym] = {"error": f"אינטראקטיב לא החזיר חוזה {sym} פעיל"}
                        continue
                    x = F.get(sym)
                    if x is not None and x["conId"] != c.conId:  # (the roll: the old contract let go)
                        try:
                            ib.cancelHistoricalData(x["bars"])
                            ib.cancelMktData(x["contract"])
                        except Exception:
                            pass
                        log.info("IBKR futures: %s rolled %s -> %s", sym, x["local"], c.localSymbol)
                        x = F.pop(sym)
                        x = None
                    if x is None:
                        ib.reqMarketDataType(1)
                        bars = ib.reqHistoricalData(c, "", "1 D", "1 min", "TRADES", False, 2, keepUpToDate=True, timeout=15)
                        if not bars:  # (refused, or timed out: ib_async gives an empty list then; asked again later)
                            try:
                                ib.cancelHistoricalData(bars)
                            except Exception:
                                pass
                            why = E.get(getattr(bars, "reqId", None)) or "אין נרות מאינטראקטיב (תם הזמן)"
                            out[sym] = {"error": f"{c.localSymbol}: {why}", "local": c.localSymbol}
                            continue
                        x = F[sym] = {"bars": bars, "contract": c, "conId": c.conId, "local": c.localSymbol,
                                      "expiry": str(c.lastTradeDateOrContractMonth)[:8], "exchange": exch,
                                      "mult": getattr(c, "multiplier", None), "at": _t.time(), "since": _t.time(),
                                      "error": None, "error_at": None, "ticker": None}
                        bars.updateEvent += (lambda *a, x=x: x.update(at=_t.time()))
                        x["ticker"] = ib.reqMktData(c, "", False, False)
                    out[sym] = {"local": x["local"], "expiry": x["expiry"], "conId": x["conId"]}
                except Exception as e:
                    log.warning("IBKR futures %s: %s", sym, e)
                    out[sym] = {"error": f"{type(e).__name__}: {e}"[:200]}
            return out
        return self.call(go, timeout=180)

    def fut_bars(self, keep=400):
        """(1.582) The followed futures: {root: {"local", "expiry", "conId", "bars": the last `keep` 1-minute bars
        [(ts, o, h, l, c, v)] (the last one forming), "at": when the bars or the quote last moved, "bid", "ask", "last",
        "bid_size", "ask_size", "quote_at", "live": True only when IBKR streams in real time, "error"}}."""
        def go(ib):
            import math
            num = lambda v: float(v) if v is not None and not (isinstance(v, float) and math.isnan(v)) and v > 0 else None
            out = {}
            for k, x in getattr(self, "_fut", {}).items():
                t = x.get("ticker")
                live = t is not None and getattr(t, "marketDataType", None) == 1
                g = (lambda f: num(getattr(t, f, None)) if live else None)
                qt = t.time.timestamp() if live and getattr(t, "time", None) else None
                bars = [(int(b.date.timestamp()), float(b.open), float(b.high), float(b.low), float(b.close), float(b.volume or 0))
                        for b in list(x["bars"])[-keep:] if hasattr(b.date, "timestamp")]
                out[k] = {"local": x["local"], "expiry": x["expiry"], "conId": x["conId"], "exchange": x["exchange"],
                          "mult": x["mult"], "bars": bars, "at": max(x["at"], qt or 0), "since": x["since"],
                          "error": x["error"], "error_at": x["error_at"], "live": live,
                          "mdt": getattr(t, "marketDataType", None) if t is not None else None,
                          "bid": g("bid"), "ask": g("ask"), "last": g("last"), "bid_size": g("bidSize"),
                          "ask_size": g("askSize"), "quote_at": qt}
            return out
        return self.call(go, timeout=20)

    # ---------- (1.584) the black box's feed: its own connection, data only ----------
    def disc_follow(self, specs, today=None, renew=()):
        """The black box's instruments (discovery.py), [(key, "STK" | "FUT", symbol, exchange)]: each one's IBKR 5-second
        bars (TRADES, all hours) and its Level 1 quote; a future's front contract (front_month: asked again each call,
        so a roll lets the old one go). renew: keys whose lines are asked again even on the same contract (silent, or
        refused). Data only. {key: {"local", "conId"} or {"error"}}."""
        def go(ib):
            from ib_async import Future, Stock, util
            import datetime as _dt
            D = self._disc = getattr(self, "_disc", {})
            E = self._disc_said = getattr(self, "_disc_said", {})
            if not getattr(self, "_disc_hooked", False):
                def said(reqId, code, msg, contract=None, *a):
                    # (only what stops a feed: warnings (10090, 10167) and a history read's errors (162) never count)
                    if code == 1101:  # (connectivity back, its data lost: every line asked again)
                        for x in list(getattr(self, "_disc", {}).values()):
                            x["error"] = f"{code}: {msg}"[:200]
                        return
                    if code not in (354, 420, 10089, 10197, 10186, 10168):
                        return
                    for x in list(getattr(self, "_disc", {}).values()):
                        if getattr(x["rt"], "reqId", None) == reqId or (
                                contract is not None and getattr(contract, "conId", None) == x["conId"]):
                            x["error"] = f"{code}: {msg}"[:200]
                ib.errorEvent += said
                self._disc_hooked = True
            day = today or _dt.datetime.now(_dt.timezone.utc).date()
            out = {}
            for key, kind, sym, exch in specs:
                try:
                    if kind == "FUT":
                        found = util.run(asyncio.wait_for(ib.reqContractDetailsAsync(Future(sym, exchange=exch, currency="USD")), 10))
                        c = front_month(found, day)
                    else:
                        c = Stock(ib_sym(sym), "SMART", "USD")
                        util.run(asyncio.wait_for(ib.qualifyContractsAsync(c), 10))
                    if c is None or not getattr(c, "conId", 0):
                        out[key] = {"error": f"אינטראקטיב לא מצא {sym}"}
                        continue
                    x = D.get(key)
                    if x is not None and x["conId"] == c.conId and key not in renew:
                        out[key] = {"local": x["local"], "conId": x["conId"]}
                        continue
                    if x is not None:
                        try:
                            ib.cancelRealTimeBars(x["rt"])
                            ib.cancelMktData(x["contract"])
                        except Exception:
                            pass
                    ib.reqMarketDataType(1)
                    rt = ib.reqRealTimeBars(c, 5, "TRADES", False)
                    D[key] = {"contract": c, "conId": c.conId, "local": getattr(c, "localSymbol", "") or sym, "rt": rt,
                              "ticker": ib.reqMktData(c, "", False, False), "sent": x["sent"] if x else 0, "error": None}
                    out[key] = {"local": D[key]["local"], "conId": c.conId}
                except Exception as e:
                    log.warning("IBKR discovery %s: %s", key, e)
                    out[key] = {"error": f"{type(e).__name__}: {e}"[:200]}
            return out
        return self.call(go, timeout=150)

    def disc_poll(self):
        """The 5-second bars each instrument got since the last poll [(ts, o, h, l, c, v)], and its quote now (real time
        only: {"bid", "ask", "bid_size", "ask_size", "last", "at"})."""
        def go(ib):
            import math
            num = lambda v: float(v) if v is not None and not (isinstance(v, float) and math.isnan(v)) and v > 0 else None
            out = {}
            for key, x in getattr(self, "_disc", {}).items():
                rt = x["rt"]
                new = []
                for b in list(rt):
                    t_ = int(b.time.timestamp()) if hasattr(b.time, "timestamp") else int(b.time)
                    if t_ > x["sent"]:
                        new.append((t_, float(b.open_), float(b.high), float(b.low), float(b.close), float(b.volume or 0)))
                if new:
                    x["sent"] = new[-1][0]
                if len(rt) > 400:
                    del rt[:-120]
                t = x["ticker"]
                q = None
                if t is not None and getattr(t, "marketDataType", 1) == 1:
                    q = {"bid": num(t.bid), "ask": num(t.ask), "bid_size": num(getattr(t, "bidSize", None)),
                         "ask_size": num(getattr(t, "askSize", None)), "last": num(t.last),
                         "at": t.time.timestamp() if getattr(t, "time", None) else None}
                    if q["bid"] is None and q["ask"] is None:
                        q = None
                out[key] = {"rt": new, "q": q, "local": x["local"], "error": x["error"]}
            return out
        return self.call(go, timeout=15)

    def disc_history(self, key, duration="5 D", size="1 min"):
        """An instrument's bars (TRADES, all hours; 1-minute, or `size`: the B2 shadow's 30 minutes) over `duration`,
        from IBKR: [(ts, o, h, l, c, v)]."""
        def go(ib):
            x = getattr(self, "_disc", {}).get(key)
            if x is None:
                return []
            bars = ib.reqHistoricalData(x["contract"], "", duration, size, "TRADES", False, 2, keepUpToDate=False,
                                        timeout=30)
            return [(int(b.date.timestamp()), float(b.open), float(b.high), float(b.low), float(b.close), float(b.volume or 0))
                    for b in bars or [] if hasattr(b.date, "timestamp")]
        return self.call(go, timeout=60)

    def radar_history(self, symbols, duration, size, limit=4):
        """Past bars of these symbols, the regular session's: {symbol: [(ts, o, h, l, c, v)]}; a daily bar's ts is 9:30
        New York of its day. A symbol IBKR has nothing for is left out."""
        def go(ib):
            from ib_async import Stock
            import datetime as _dt
            from zoneinfo import ZoneInfo
            ny = ZoneInfo("America/New_York")

            def ts_of(d):
                if hasattr(d, "timestamp"):
                    return int(d.timestamp())
                return int(_dt.datetime(d.year, d.month, d.day, 9, 30, tzinfo=ny).timestamp())

            async def all_():
                gate = asyncio.Semaphore(limit)
                out = {}

                async def one(sym):
                    async with gate:
                        try:
                            c = Stock(ib_sym(sym), "SMART", "USD")
                            await ib.qualifyContractsAsync(c)
                            bars = await ib.reqHistoricalDataAsync(c, "", duration, size, "TRADES", True, 2, timeout=60)
                            got = [(ts_of(b.date), float(b.open), float(b.high), float(b.low), float(b.close), float(b.volume or 0))
                                   for b in bars or []]
                            if got:
                                out[sym] = got
                        except Exception as e:
                            log.warning("IBKR radar history %s: %s", sym, e)
                await asyncio.gather(*(one(s) for s in symbols))
                return out
            return ib.run(all_())
        return self.call(go, timeout=150)

    # ---------- the radar's trading mode (radar_trade.py, 1.570): on the radar's own connection (client id 9) ----------
    # (only orders this connection placed, with orderRef "radar:SYM", are ever changed or cancelled here: matched by their
    #  id, this client id and that ref together. reqAllOpenOrders puts other clients' orders in the same list, and order
    #  ids are each client's own: an id alone could name Atlas' order)
    LIVE_ST = ("PreSubmitted", "Submitted", "PendingSubmit", "ApiPending", "PendingCancel", "ValidationError")
    # (ValidationError: ib_async's state for an order IBKR warned about, or whose change it refused: it still rests)

    def accounts(self):
        return self.call(lambda ib: list(ib.managedAccounts()), timeout=15)

    def match_symbols(self, pattern):
        """IBKR's stocks matching what was typed (reqMatchingSymbols): [{"symbol", "name", "exchange"}], US stocks in
        dollars only."""
        def go(ib):
            out = []
            for d in ib.reqMatchingSymbols(str(pattern)) or []:
                c = d.contract
                if getattr(c, "secType", "") != "STK" or getattr(c, "currency", "") != "USD":
                    continue
                out.append({"symbol": yh(c.symbol), "name": getattr(c, "description", "") or "",
                            "exchange": getattr(c, "primaryExchange", "") or getattr(c, "exchange", "")})
            return out
        return self.call(go, timeout=20)

    def _radar_own(self, ib, symbol, live_only=True):
        ref = f"radar:{symbol}"
        out = []
        for t in ib.openTrades() if live_only else ib.trades():
            o = t.order
            if getattr(o, "orderRef", "") != ref or getattr(o, "clientId", None) != self.client_id or not (o.orderId or 0) > 0:
                continue
            if live_only and (getattr(t.orderStatus, "status", "") or "") not in self.LIVE_ST:
                continue
            out.append(t)
        return out

    @staticmethod
    def _radar_leg(t):
        o, st = t.order, t.orderStatus
        num = lambda v: None if v is None or v != v or abs(v) > 1e300 else float(v)
        return {"id": o.orderId, "type": o.orderType, "action": o.action, "qty": float(o.totalQuantity),
                "aux": num(getattr(o, "auxPrice", None)), "lmt": num(getattr(o, "lmtPrice", None)),
                "trail_pct": num(getattr(o, "trailingPercent", None)), "trail_stop": num(getattr(o, "trailStopPrice", None)),
                "oca": getattr(o, "ocaGroup", "") or "", "parent": getattr(o, "parentId", 0) or 0,
                "status": getattr(st, "status", "") or "", "filled": float(getattr(st, "filled", 0) or 0)}

    def radar_book(self, symbol, others=False):
        """A symbol as the trading mode sees it: the account's position in it {"shares", "avg"} (all books'), this
        connection's own live orders on it, its own fills today ({"exec", "order", "side", "shares", "price", "time"}),
        and with others: how many live orders other programs (Atlas, the mentor, IBKR's app) have on it, from IBKR's
        answer now (reqAllOpenOrders alone: a non-master client hears nothing more of another's order, so the copy it
        kept from an earlier answer would stay "live" after it was cancelled)."""
        def go(ib):
            pos = [p for p in ib.positions() if yh(p.contract.symbol) == symbol and p.position]
            shares = sum(float(p.position) for p in pos)
            avg = (sum(float(p.position) * float(p.avgCost) for p in pos) / shares) if shares else None
            legs = [self._radar_leg(t) for t in self._radar_own(ib, symbol)]
            ref = f"radar:{symbol}"
            fills = []
            for f in ib.fills():
                e = f.execution
                if getattr(e, "orderRef", "") == ref and yh(f.contract.symbol) == symbol:
                    fills.append({"exec": e.execId, "order": e.orderId, "side": e.side, "shares": float(e.shares),
                                  "price": float(e.price), "time": f.time.timestamp() if getattr(f, "time", None) else None,
                                  "fee": fill_fee(f)})
            n_others = None
            if others:
                try:
                    now_ = ib.reqAllOpenOrders()
                except Exception as e:
                    log.warning("IBKR all open orders (radar): %s", e)
                    now_ = None
                if now_ is not None:
                    n_others = sum(1 for t in now_ if yh(t.contract.symbol) == symbol
                                   and getattr(t.order, "clientId", None) != self.client_id
                                   and (getattr(getattr(t, "orderStatus", None), "status", "Submitted") or "Submitted") in self.LIVE_ST)
            return {"shares": shares, "avg": avg, "legs": legs, "fills": fills, "others": n_others}
        return self.call(go, timeout=30)

    @staticmethod
    def _await_fill(ib, t, qty, seconds):
        for _ in range(int(seconds / POLL)):  # (1.599, S6: every 50 ms, the same seconds in all)
            if float(getattr(t.orderStatus, "filled", 0) or 0) >= qty - 1e-9:
                break
            if (getattr(t.orderStatus, "status", "") or "") in IbGateway.DEAD:
                break
            ib.sleep(POLL)
        st = t.orderStatus
        return float(getattr(st, "filled", 0) or 0), (float(getattr(st, "avgFillPrice", 0) or 0) or None)

    def _settle(self, ib, t, seconds=3.0):
        """(ib's thread) An order whose answer came back mixed: waited for till it is done (filled or dead), its fill now."""
        for _ in range(int(seconds / POLL)):
            if (getattr(t.orderStatus, "status", "") or "") in self.DEAD + ("Filled",):
                break
            ib.sleep(POLL)
        return float(getattr(t.orderStatus, "filled", 0) or 0)

    def _radar_lone_stop(self, ib, c, symbol, action, qty, kind, pct, price, oca):
        """(ib's thread) A stop placed alone on shares that came in without theirs: (its order, None) or (None, why)."""
        try:
            group, gtype = self._radar_group(ib, symbol, oca) if oca else (None, 2)  # (1.576: IBKR's group, its echo)
            o = radar_stop(action, qty, kind, pct, price, group)
            if group:
                o.ocaType = gtype
            o.orderId, o.orderRef = ib.client.getReqId(), f"radar:{symbol}"
            self.await_answer(ib, [ib.placeOrder(c, o)], ["הסטופ"])
            return o, None
        except Exception as e:
            return None, str(e)

    def radar_enter(self, symbol, action, qty, limit, stop_kind, stop_pct, stop_price, tp_price, wait=8.0):
        """The trading mode's entry: radar_bracket sent, IBKR's answer checked (await_answer: a refused entry leaves
        nothing resting), its fill waited for, and what of the limit didn't fill in `wait` seconds cancelled (its legs
        then cover what filled: the trading mode resizes them). Whenever shares came in and the stop isn't live (refused,
        at once or a moment later), a stop is placed again alone on them (never a position without one), and "warn"
        says so. {"parent", "stop", "target", "oca", "filled", "avg", "status", "confirmed", "note", "warn"}."""
        stamps = []  # (1.597: each step's time, read only)
        step = lambda k: stamps.append((k, time.time()))

        def go(ib):
            from ib_async import Stock
            step("start")
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            step("qualified")
            if not getattr(c, "conId", 0):
                raise OrderRefused(f"אינטראקטיב לא מצא מניה בסימול {symbol}")
            parent, st, target, oca = radar_bracket(symbol, action, qty, limit, stop_kind, stop_pct, stop_price, tp_price,
                                                    ib.client.getReqId)
            legs = [st] + ([target] if target else [])
            trades = [ib.placeOrder(c, parent)] + [ib.placeOrder(c, o) for o in legs]
            step("placed")
            out = "SELL" if action == "BUY" else "BUY"
            dead = lambda t: (getattr(t.orderStatus, "status", "") or "") in self.DEAD
            warn = None
            try:
                got = self.await_answer(ib, trades, ["הכניסה", "הסטופ", "הטייק פרופיט"])
            except OrderRefused as e:
                # (a refusal can race the fill: the entry waited for till it is done before it is called refused)
                if not self._settle(ib, trades[0]):
                    raise
                got = {"status": getattr(trades[0].orderStatus, "status", "") or "", "confirmed": True, "note": str(e)}
                warn = str(e)
            step("answered")
            filled, avg = self._await_fill(ib, trades[0], qty, wait)
            step("filled" if filled >= qty - 1e-9 else "fill_wait_over")
            if filled < qty - 1e-9 and not dead(trades[0]) and (getattr(trades[0].orderStatus, "status", "") or "") != "Filled":
                try:  # (the rest of the limit: not left to fill later, unseen)
                    ib.cancelOrder(parent)
                except Exception:
                    pass
                filled = self._settle(ib, trades[0])
                avg = float(getattr(trades[0].orderStatus, "avgFillPrice", 0) or 0) or avg
                ib.sleep(1.0)  # (what IBKR does with the legs of a parent cancelled part filled: seen before they're judged)
            if filled and dead(trades[1]):
                o, why = self._radar_lone_stop(ib, c, symbol, out, filled, stop_kind, stop_pct, stop_price, oca)
                st = o
                warn = (warn + ". " if warn else "הסטופ נדחה אחרי שהכניסה התמלאה. ") + (
                    "סטופ חדש הוצב לבד על המניות שנכנסו" if o is not None
                    else f"גם סטופ לבד נכשל ({why}): הפוזיציה בלי סטופ באינטראקטיב, לסגור או להציב ידנית")
            if target is not None and dead(trades[-1]):
                target = None
            return {"parent": parent.orderId, "stop": st.orderId if st is not None else None,
                    "target": target.orderId if target is not None else None, "oca": oca, "filled": filled, "avg": avg,
                    "warn": warn, **got, "steps": stamps}
        return self.call(go, timeout=60, queued=20)

    def _hook_echo(self, ib):
        """(1.576) IBKR's own copy of each of this connection's orders, its OCA group, OCA type and parent as IBKR holds
        them, kept from its echo (openOrder). ib_async keeps our order as we sent it, but IBKR puts a bracket's children
        into a group of its own (ignoring the name we gave), so a change sent with our name was "a revision of the OCA
        group", refused (Error 10326, the PLTR stop on 14.12.2026)."""
        self._echo = getattr(self, "_echo", None) or {}
        w = getattr(ib, "wrapper", None)
        if w is None or getattr(w, "_polybot_echo", False):
            return
        orig = w.openOrder

        def openOrder(orderId, contract, order, orderState, _orig=orig):
            try:
                if not getattr(order, "whatIf", False):
                    # (1.604, O1: also the prices and the size IBKR now holds, and the echo's number: a change is done
                    #  the moment IBKR echoes it back with what was sent)
                    self._echo_n = getattr(self, "_echo_n", 0) + 1
                    self._echo[(getattr(order, "clientId", None), getattr(order, "orderId", None) or orderId)] = {
                        "ocaGroup": getattr(order, "ocaGroup", "") or "", "ocaType": getattr(order, "ocaType", 0) or 0,
                        "parentId": getattr(order, "parentId", 0) or 0, "seq": self._echo_n,
                        "orderType": getattr(order, "orderType", "") or "",
                        "auxPrice": getattr(order, "auxPrice", None), "lmtPrice": getattr(order, "lmtPrice", None),
                        "trailingPercent": getattr(order, "trailingPercent", None),
                        "totalQuantity": getattr(order, "totalQuantity", None),
                        "status": getattr(orderState, "status", "") or ""}
            except Exception:
                pass
            return _orig(orderId, contract, order, orderState)
        w.openOrder = openOrder
        w._polybot_echo = True

    def _ibkr_order(self, ib, order_id, ask=True):
        """(1.576) IBKR's own OCA group, type and parent of this connection's order, from its echo; asked once more of
        IBKR when not heard yet. None when IBKR never said."""
        echo = getattr(self, "_echo", None) or {}
        got = echo.get((self.client_id, order_id))
        if got is None and ask:
            try:
                ib.reqOpenOrders()
            except Exception:
                pass
            got = (getattr(self, "_echo", None) or {}).get((self.client_id, order_id))
        return got

    def _radar_group(self, ib, symbol, fallback):
        """(1.576) The OCA group IBKR holds the radar's stop and take-profit in now (its echo of them), so a close or a
        leg added later joins the same group as they are in; `fallback` (the name we gave) when IBKR never said."""
        for t in self._radar_own(ib, symbol):
            got = self._ibkr_order(ib, t.order.orderId, ask=False)
            if got and got.get("ocaGroup"):
                return got["ocaGroup"], got.get("ocaType") or 2
        for t in self._radar_own(ib, symbol)[:1]:
            got = self._ibkr_order(ib, t.order.orderId)
            if got and got.get("ocaGroup"):
                return got["ocaGroup"], got.get("ocaType") or 2
        return fallback, 2

    def _radar_modify_in(self, ib, symbol, order_id, seconds, fields, fast=False):
        """(ib's thread) One of this connection's own radar orders changed, then IBKR's answer: (True, "") or (False, why).
        Sent with transmit on (a bracket's stop was built with it off: a change sent so would wait at the gateway, never
        reaching IBKR); a trailing stop's a percent only, never a trailing amount beside it."""
        t = next((t for t in self._radar_own(ib, symbol) if t.order.orderId == order_id), None)
        if t is None:
            return False, "ההוראה כבר לא ממתינה באינטראקטיב"
        import copy
        n0 = len(getattr(t, "log", None) or [])
        o = copy.copy(t.order)  # (a copy: the order as it rests stays in t.order until IBKR echoes the change)
        for k, v in fields.items():
            setattr(o, k, v if k == "totalQuantity" or not isinstance(v, float) else (round(v, 2) if k == "trailingPercent" else px(v)))
        o.transmit = True
        if o.orderType == "TRAIL" and getattr(o, "trailingPercent", None):
            from ib_async.util import UNSET_DOUBLE
            o.auxPrice = UNSET_DOUBLE
        # (1.576: the OCA group, its type and the parent exactly as IBKR holds them, never the name we gave: IBKR puts a
        #  bracket's children in a group of its own, and a change carrying another group is refused, Error 10326)
        echo = self._ibkr_order(ib, order_id)
        if echo is not None:
            o.ocaGroup, o.ocaType, o.parentId = echo["ocaGroup"], echo["ocaType"], echo["parentId"]
        ok, why, code = self._radar_send_change(ib, t, o, n0, seconds, fast, symbol)
        if (not ok and code in (10326, 10327) and getattr(o, "parentId", 0)
                and (getattr(t.orderStatus, "status", "") or "") in self.LIVE_ST):
            # (the entry filled long ago: the change sent once more without its parent, as IBKR asks of a child whose
            #  parent is done; refused again, the order rests as it was)
            o2 = copy.copy(o)
            o2.parentId = 0
            ok, why, _ = self._radar_send_change(ib, t, o2, len(getattr(t, "log", None) or []), seconds, fast, symbol)
        return ok, why

    @staticmethod
    def _echo_matches(o, e):
        """(1.604, O1) IBKR's echo holds exactly what was sent: the size, the OCA group, and the price that moved (a
        stop's trigger, a limit's price, a trailing stop's percent; a trail's own stop price IBKR moves by itself)."""
        def same(a, b, tol):
            try:
                return a is not None and b is not None and abs(float(a) - float(b)) <= tol
            except (TypeError, ValueError):
                return False
        if not same(getattr(o, "totalQuantity", None), e.get("totalQuantity"), 1e-6):
            return False
        if (getattr(o, "ocaGroup", "") or "") and (getattr(o, "ocaGroup", "") or "") != (e.get("ocaGroup") or ""):
            return False
        kind = getattr(o, "orderType", "") or ""
        if kind.startswith("TRAIL"):
            return same(getattr(o, "trailingPercent", None), e.get("trailingPercent"), 1e-6)
        if kind in ("STP", "STP LMT") and not same(getattr(o, "auxPrice", None), e.get("auxPrice"), 1e-6):
            return False
        if kind in ("LMT", "STP LMT") and not same(getattr(o, "lmtPrice", None), e.get("lmtPrice"), 1e-6):
            return False
        if (e.get("status") or "") not in ("PreSubmitted", "Submitted"):
            return False  # (the chaos review: an echo of an order no longer resting is no change done)
        return kind in ("STP", "STP LMT", "LMT")

    @staticmethod
    def _refusals(t, n0):
        new = (getattr(t, "log", None) or [])[n0:]
        return [e for e in new if getattr(e, "errorCode", 0) and not 2000 <= e.errorCode < 3000 and e.errorCode != 399]

    def _radar_send_change(self, ib, t, o, n0, seconds, fast=False, symbol=None):
        """(ib's thread) A change sent and IBKR's answer: (ok, why, IBKR's error code or None). fast (1.604, O1, the
        owner's choice, PAPER first): done the moment IBKR echoes the order back holding exactly what was sent, the
        rest of the `seconds` watched in the background (a late refusal kept in `late_refused`); no echo in time: the
        `seconds` of silence as before."""
        key = (self.client_id, getattr(o, "orderId", None))
        # (the chaos review: one change of a stock's orders at IBKR at a time, so a late refusal is never read as the
        #  next one's; the one still watched waited out first, at most its 3 s, as every change waited before)
        for _ in range(int(seconds / POLL) + 1):
            self._check_watch()
            if not any(x["sym"] == symbol for x in (getattr(self, "_watching", None) or [])):
                break
            ib.sleep(POLL)
        seq0 = ((getattr(self, "_echo", None) or {}).get(key) or {}).get("seq", 0)
        ib.placeOrder(t.contract, o)
        if fast:
            for _ in range(int(seconds / POLL)):
                ib.sleep(POLL)
                if self._refusals(t, n0) or (getattr(t.orderStatus, "status", "") or "") in self.DEAD:
                    break  # (refused: said below, as before)
                e = (getattr(self, "_echo", None) or {}).get(key)
                if e and e.get("seq", 0) > seq0 and self._echo_matches(o, e):
                    self._watch_change(t, n0, seconds, symbol, key[1])
                    return True, "", None
            else:
                return True, "", None  # (the whole `seconds` silent: as before)
        for _ in range(int(seconds / 0.5) if not fast else 1):
            if not fast:
                ib.sleep(0.5)
            bad = self._refusals(t, n0)
            if bad or (getattr(t.orderStatus, "status", "") or "") in self.DEAD:
                # (ib_async marks an order whose change was refused cancelled, though it still rests as it was: IBKR's
                #  own list read again before anything is said of it)
                try:
                    ib.reqOpenOrders()
                except Exception:
                    pass
                if bad:
                    return False, (getattr(bad[-1], "message", "") or f"Error {bad[-1].errorCode}"), bad[-1].errorCode
                return False, "אינטראקטיב לא אישרה את השינוי", None
        return True, "", None

    def _watch_change(self, t, n0, seconds, symbol, order_id):
        """(1.604, O1) A change IBKR echoed, watched for the rest of its `seconds` on the connection's own thread (its
        idle loop): an error of IBKR's on it after the echo is a late refusal, kept in `late_refused` for the trade."""
        w = [x for x in (getattr(self, "_watching", None) or []) if x["order"] != order_id]  # (a newer change supersedes)
        self._watching = w + [{"t": t, "n0": n0, "until": time.time() + seconds, "sym": symbol, "order": order_id}]

    def _check_watch(self):
        """(ib's thread, cheap) The changes still watched: a refusal said, the ones past their seconds let go."""
        w = getattr(self, "_watching", None)
        if not w:
            return
        keep, now = [], time.time()
        for x in w:
            # (202 or a dead status: cancelled, by its OCA sibling's fill or by the change itself: said as "gone", the
            #  trade looks again at IBKR's legs and alerts only if its position is still open with no stop)
            bad = self._refusals(x["t"], x["n0"])
            dead = (getattr(x["t"].orderStatus, "status", "") or "") in self.DEAD
            if bad or dead:
                try:
                    self.ib.reqOpenOrders()
                except Exception:
                    pass
                with _LATE_LOCK:  # (taken by the radar's loop on its own thread)
                    code = bad[-1].errorCode if bad else None
                    self.late_refused = (getattr(self, "late_refused", None) or []) + [{
                        "sym": x["sym"], "order": x["order"], "at": now, "code": code,
                        "gone": code == 202 or (dead and not bad),
                        "why": (getattr(bad[-1], "message", "") or f"Error {code}") if bad else "ההוראה בוטלה"}]
                log.warning("IBKR: a change of order %s (%s) answered after its echo: %s", x["order"], x["sym"],
                            bad[-1] if bad else "dead")
            elif now < x["until"]:
                keep.append(x)
        self._watching = keep

    def _unwatch(self, symbol):
        """(ib's thread; the chaos review) A close or a cancel of the stock's orders: what follows is ours, never a late
        refusal of the change watched."""
        self._watching = [x for x in (getattr(self, "_watching", None) or []) if x["sym"] != symbol]

    def take_late_refused(self):
        """(1.604, O1) The late refusals since the last ask, taken (the trade's tick says them)."""
        with _LATE_LOCK:
            got, self.late_refused = list(getattr(self, "late_refused", None) or []), []
        return got

    def radar_modify(self, symbol, order_id, seconds=3.0, fast=False, **fields):
        """A resting radar order of this connection changed (a stop's auxPrice, a trailing stop's trailingPercent and
        trailStopPrice, a take-profit's lmtPrice, the legs' totalQuantity): {"ok", "why"}. fast: see _radar_send_change."""
        def go(ib):
            ok, why = self._radar_modify_in(ib, symbol, order_id, seconds, fields, fast)
            return {"ok": ok, "why": why}
        return self.call(go, timeout=20, queued=20)

    def radar_add(self, symbol, action, qty, limit, position, legs, wait=8.0, fast=False):
        """More shares in the radar's position: a marketable limit for the day the same way (what of it didn't fill in
        `wait` seconds cancelled), then, once shares came in, the position's own stop and take-profit (legs: {order id:
        extra fields, e.g. a trailing stop's starting price now}) resized to what they have filled plus the position now
        (`position`, before the add, plus what the add filled). {"id", "filled", "avg", "resized", "failed", ...}."""
        def go(ib):
            from ib_async import LimitOrder, Stock
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            if not getattr(c, "conId", 0):
                raise OrderRefused(f"אינטראקטיב לא מצא מניה בסימול {symbol}")
            o = LimitOrder(action, qty, px(limit), tif="DAY")
            o.orderId, o.orderRef = ib.client.getReqId(), f"radar:{symbol}"
            t = ib.placeOrder(c, o)
            got = self.await_answer(ib, [t], ["ההוספה"])
            filled, avg = self._await_fill(ib, t, qty, wait)
            if filled < qty - 1e-9 and (getattr(t.orderStatus, "status", "") or "") not in self.DEAD + ("Filled",):
                try:
                    ib.cancelOrder(o)
                except Exception:
                    pass
                filled = self._settle(ib, t)
                avg = float(getattr(t.orderStatus, "avgFillPrice", 0) or 0) or avg
            resized, failed = [], []
            if filled:
                for leg in self._radar_own(ib, symbol):
                    if leg.order.orderId not in legs:
                        continue
                    done = float(getattr(leg.orderStatus, "filled", 0) or 0)
                    ok, why = self._radar_modify_in(ib, symbol, leg.order.orderId, 3.0,
                                                    dict(legs[leg.order.orderId] or {}, totalQuantity=done + position + filled),
                                                    fast)
                    (resized.append(leg.order.orderId) if ok else failed.append((leg.order.orderId, why)))
            return {"id": o.orderId, "filled": filled, "avg": avg, "resized": resized, "failed": failed, **got}
        return self.call(go, timeout=60, queued=20)

    def radar_close(self, symbol, action, qty, oca=None, restore=None, wait=8.0, applied=None, opened=None):
        """The radar's position closed, atomically and never past zero (1.582, the owner & advisor, 14.12.2026:
        allow_flip off): (1) its stop and target cancelled first, and their end confirmed (each one cancelled, or filled in
        that same second, and none still among IBKR's open orders); not confirmed, nothing is sent; (2) the shares that
        closed meanwhile taken off `qty` (the larger of: the legs' fills during the cancel, and this connection's closing
        fills on it that the ledger hasn't taken in, `applied` being the fills' keys it has since `opened`), and the bound
        the account's position read again from IBKR (its own account; on the position's own side: another program's
        shares are never sold); (3) a market order for exactly that, alone, or none if nothing is left. Not filled within
        `wait` (or refused): that order cancelled and confirmed, the position read again and the stop placed back, alone,
        on what is left (restore: {"kind", "pct", "price"}; the target is not), so a stop and a close never rest together.
        {"id", "filled", "avg", "cancelled", "left", "way", "qty", "live", "legs_filled", "warn", ...}."""
        stamps = []  # (1.597: each step's time, read only: [(step, unix time)])
        step = lambda k: stamps.append((k, time.time()))

        def go(ib):
            from ib_async import MarketOrder, Stock, util
            self._unwatch(symbol)
            step("start")
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            step("qualified")
            if not getattr(c, "conId", 0):
                raise OrderRefused(f"אינטראקטיב לא מצא מניה בסימול {symbol}")
            done_ = lambda x: (getattr(x.orderStatus, "status", "") or "") in self.DEAD + ("Filled",)
            filled_ = lambda x: float(getattr(x.orderStatus, "filled", 0) or 0)
            sign = 1 if action == "SELL" else -1  # (closing a long sells; closing a short buys)
            ref = f"radar:{symbol}"

            def bounded(coro_fn, seconds, fallback):
                """(an ask of IBKR's that can't hang the close: ib_async waits forever by default)"""
                try:
                    return util.run(asyncio.wait_for(coro_fn(), seconds))
                except Exception as e:
                    log.warning("IBKR (radar close) %s: %s", getattr(coro_fn, "__name__", "ask"), e)
                    return fallback()

            legs = list(self._radar_own(ib, symbol))
            acct = next((getattr(x.order, "account", "") for x in legs if getattr(x.order, "account", "")), "")

            def live_qty():
                """(the account's shares in it now, as IBKR answers, signed; its live copy when the ask fails)"""
                pos = bounded(ib.reqPositionsAsync, 4, ib.positions)
                return sum(float(p.position) for p in pos or []
                           if (not acct or getattr(p, "account", acct) == acct)
                           and (getattr(p.contract, "conId", None) == c.conId
                                or yh(p.contract.symbol) == symbol and (getattr(p.contract, "secType", "STK") or "STK") == "STK"))

            def unseen_closing():
                """(this connection's closing fills on it the ledger hasn't taken in: a leg that filled just before)"""
                key = lambda e: e.rsplit(".", 1)[0] if e.count(".") >= 2 else e
                side, seen, n = ("SLD" if action == "SELL" else "BOT"), set(applied or ()), {}
                for f in ib.fills():
                    e = f.execution
                    t_ = f.time.timestamp() if getattr(f, "time", None) else None
                    if getattr(e, "orderRef", "") == ref and e.side == side and key(str(e.execId)) not in seen \
                            and (opened is None or t_ is None or t_ >= opened - 5):
                        n[key(str(e.execId))] = float(e.shares)
                return sum(n.values())

            def stop_back(n, why):
                if n <= 0:
                    return why
                if not restore:
                    return f"{why} · הפוזיציה בלי סטופ ({n:g})"
                # (alone, never in the old group: IBKR could cancel or shrink a new member of a group a leg filled in)
                so, w = self._radar_lone_stop(ib, c, symbol, action, n, restore["kind"], restore.get("pct"), restore["price"], None)
                return (f"{why} · הסטופ הוצב מחדש על {n:g} (היעד לא)" if so is not None
                        else f"{why} · גם הצבת הסטופ מחדש נכשלה ({w}): הפוזיציה בלי סטופ")

            # (1) the stop and the target cancelled, their end confirmed
            f0 = {x.order.orderId: filled_(x) for x in legs}
            for x in legs:
                try:
                    ib.cancelOrder(x.order)
                except Exception:
                    pass
            step("cancel_sent")
            for _ in range(int(15.0 / POLL)):  # (1.599, S6: every 50 ms; IBKR's open orders still asked after it)
                if all(done_(x) for x in legs):
                    break
                ib.sleep(POLL)
            step("cancel_done")
            if legs:  # (a local "cancelled" is not IBKR's word: none of them may still be among its open orders)
                still = bounded(ib.reqOpenOrdersAsync, 4, lambda: None)
                ids = {x.order.orderId for x in legs}
                if still is None:
                    left = sorted(ids)
                else:
                    left = sorted({x.order.orderId for x in still if x.order.orderId in ids
                                   and getattr(x.order, "clientId", self.client_id) == self.client_id
                                   and (getattr(x.orderStatus, "status", "") or "") not in self.DEAD + ("Filled",)}
                                  | {x.order.orderId for x in legs if not done_(x)})
            else:
                left = []
            step("open_orders")
            cancelled = [x.order.orderId for x in legs if x.order.orderId not in left]
            if left:
                raise OrderRefused(f"ביטול הסטופ/היעד ({', '.join(f'#{i}' for i in left)}) לא אושר מול אינטראקטיב תוך 15 "
                                   "שניות: לא נשלחה סגירה. ייתכן שהסטופ כבר בוטל: לבדוק באינטראקטיב")
            legs_filled = sum(max(0.0, filled_(x) - f0.get(x.order.orderId, 0.0)) for x in legs)
            # (2) what is left on the position's side
            ib.sleep(0.3)
            closed = max(legs_filled, unseen_closing())
            live = live_qty()
            step("positions")
            n = float(int(max(0.0, min(float(qty) - closed, live * sign)) + 1e-9))  # (whole shares)
            base = {"cancelled": cancelled, "left": [], "live": live, "legs_filled": closed, "steps": stamps}
            short = (f"נסגרו רק {n:g} מתוך {float(qty) - closed:g}: הפוזיציה בחשבון קטנה יותר (תוכנית אחרת?)"
                     if 0 < n < float(qty) - closed - 1e-9 else None)
            if n <= 0:
                return {"id": None, "filled": 0.0, "avg": None, "way": "flat", "qty": 0.0, "warn": None, **base}
            # (3) exactly that, at the market, alone
            o = MarketOrder(action, n, tif="DAY")
            o.orderId, o.orderRef = ib.client.getReqId(), ref
            try:
                t = ib.placeOrder(c, o)
                step("placed")
                got = self.await_answer(ib, [t], ["הסגירה"])
                step("answered")
            except OrderRefused as e:
                raise OrderRefused(stop_back(n, f"הסגירה נדחתה: {e}"))
            filled, avg = self._await_fill(ib, t, n, wait)
            step("filled" if filled >= n - 1e-9 else "fill_wait_over")
            if filled < n - 1e-9:
                try:
                    ib.cancelOrder(o)
                except Exception:
                    pass
                for _ in range(int(15.0 / POLL)):
                    if done_(t):
                        break
                    ib.sleep(POLL)
                filled = filled_(t)
                avg = (float(getattr(t.orderStatus, "avgFillPrice", 0) or 0) or None)
                if not done_(t):
                    # (the close still works at IBKR and its end isn't confirmed: no stop beside it, it could pass zero)
                    return {"id": o.orderId, "filled": filled, "avg": avg, "way": "cancel-first", "qty": n,
                            "warn": "הסגירה לא התמלאה וביטולה לא אושר: אין סטופ עד שתתמלא או תבוטל", **base, **got}
                ib.sleep(0.3)
                rest = float(int(max(0.0, min(n - filled, live_qty() * sign)) + 1e-9))
                warn = stop_back(rest, f"הסגירה התמלאה {filled:g}/{n:g} ובוטלה") if rest > 0 else short
                return {"id": o.orderId, "filled": filled, "avg": avg, "way": "cancel-first", "qty": n, "warn": warn,
                        **base, **got}
            return {"id": o.orderId, "filled": filled, "avg": avg, "way": "cancel-first", "qty": n, "warn": short,
                    **base, **got}
        return self.call(go, timeout=90, queued=20)

    def radar_place_leg(self, symbol, kind, action, qty, price, oca, stop_kind=None, stop_pct=None):
        """A leg added to the radar's position (its take-profit, kind "tp", or its stop, kind "stop"), in its OCA group,
        IBKR's answer checked. Its order id."""
        def go(ib):
            from ib_async import LimitOrder, Stock
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            # (1.576: into the group IBKR holds the position's other leg in, from its echo: a bracket's children are in a
            #  group of IBKR's own, and a leg put in the name we gave would not cancel with them)
            group, gtype = self._radar_group(ib, symbol, oca) if oca else (None, 2)
            if kind == "tp":
                o = LimitOrder(action, qty, px(price), tif="GTC")
                if group:
                    o.ocaGroup, o.ocaType = group, gtype
            else:
                o = radar_stop(action, qty, stop_kind, stop_pct, price, group)
                if group:
                    o.ocaType = gtype
            o.orderId, o.orderRef = ib.client.getReqId(), f"radar:{symbol}"
            self.await_answer(ib, [ib.placeOrder(c, o)], ["הטייק פרופיט" if kind == "tp" else "הסטופ"])
            return o.orderId
        return self.call(go, timeout=20, queued=20)

    def radar_cancel(self, symbol, order_id):
        """One of this connection's own radar orders cancelled, confirmed: True when IBKR took the cancel."""
        def go(ib):
            self._unwatch(symbol)
            t = next((t for t in self._radar_own(ib, symbol) if t.order.orderId == order_id), None)
            if t is None:
                return False
            ib.cancelOrder(t.order)
            for _ in range(int(3.0 / POLL)):
                if (getattr(t.orderStatus, "status", "") or "") in self.DEAD:
                    return True
                ib.sleep(POLL)
            return (getattr(t.orderStatus, "status", "") or "") in self.DEAD
        return self.call(go, timeout=20)

    def _drop(self, ib, symbol):
        s = self._live.pop(symbol, None)
        if not s:
            return
        try:
            ib.cancelMktData(s["contract"])
            if s["bars"] is not None:
                ib.cancelHistoricalData(s["bars"])
        except Exception:
            pass

    def positions(self):
        """{symbol: (shares, average cost)}."""
        def go(ib):
            return {yh(p.contract.symbol): (float(p.position), float(p.avgCost)) for p in ib.positions() if p.position}
        return self.call(go)

    def modify(self, order_id, **fields):
        """Change a resting order (its lmtPrice / auxPrice); False when it no longer rests."""
        def go(ib):
            for t in ib.openTrades():
                if t.order.orderId == order_id and getattr(t.order, "clientId", 0) in (self.client_id, 0, None):  # (1.570: not another client's, the radar's: ids are each client's own)
                    for k, v in fields.items():
                        setattr(t.order, k, round(v, 2) if isinstance(v, float) else v)
                    ib.placeOrder(t.contract, t.order)
                    return True
            return False
        return self.call(go)

    def modify_checked(self, order_id, seconds=3.0, **fields):
        """(1.522) modify(), then IBKR's answer: False when it no longer rests, or IBKR said no to the change (an error
        on the order after it, not a 2xxx notice); the order is then as it was."""
        def go(ib):
            for t in ib.openTrades():
                if t.order.orderId == order_id and getattr(t.order, "clientId", 0) in (self.client_id, 0, None):  # (1.570: not another client's, the radar's: ids are each client's own)
                    n0 = len(getattr(t, "log", None) or [])
                    for k, v in fields.items():
                        setattr(t.order, k, round(v, 2) if isinstance(v, float) else v)
                    ib.placeOrder(t.contract, t.order)
                    for _ in range(int(seconds / 0.5)):
                        ib.sleep(0.5)
                        new = (getattr(t, "log", None) or [])[n0:]
                        if any(getattr(e, "errorCode", 0) and not 2000 <= e.errorCode < 3000 and e.errorCode != 399 for e in new):
                            return False
                        if (getattr(t.orderStatus, "status", "") or "") in self.DEAD:
                            return False
                    return True
            return False
        return self.call(go)

    def cancel(self, order_id):
        def go(ib):
            for t in ib.openTrades():
                if t.order.orderId == order_id and getattr(t.order, "clientId", 0) in (self.client_id, 0, None):  # (1.570: not another client's, the radar's: ids are each client's own)
                    ib.cancelOrder(t.order)
                    return True
            return False
        return self.call(go)

    def close_position(self, symbol, session):
        """The owner closes a position: the stops and targets resting on it cancelled, then all its shares
        sold at the market (during the session; at the next open otherwise); a short's bought back the same way
        (the mentor's shorts, 1.493). {"order", "shares"}."""
        def go(ib):
            from ib_async import MarketOrder, Stock
            held = sum(float(p.position) for p in ib.positions() if yh(p.contract.symbol) == symbol)
            if not held:
                raise ValueError(f"אין פוזיציה ב-{symbol} בחשבון")
            act = "SELL" if held > 0 else "BUY"
            # (a sell resting on it that another program placed, IBKR's own app: this connection can't cancel it, and
            #  after the sale it would open a short when it triggers. Said before anything is done; 27.11.2026)
            live = ("PreSubmitted", "Submitted", "PendingSubmit", "ApiPending")
            theirs = [t for t in self._all_orders(ib) if yh(t.contract.symbol) == symbol and t.order.action == act
                      and getattr(t.order, "clientId", self.client_id) not in (self.client_id, None)
                      and getattr(getattr(t, "orderStatus", None), "status", "Submitted") in live]
            if theirs:
                raise OrderRefused(f"יש על {symbol} הוראת {'מכירה' if act == 'SELL' else 'קנייה'} שנשלחה מהאפליקציה של אינטראקטיב ({len(theirs)}): בטל אותה שם קודם, "
                                   + ("אחרת אחרי הסגירה היא תפתח שורט כשתופעל" if act == "SELL" else "אחרת אחרי הסגירה היא תקנה מניות כשתופעל"))
            for t in ib.openTrades():
                if yh(t.contract.symbol) == symbol and t.order.action == act:
                    ib.cancelOrder(t.order)
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            o = MarketOrder(act, abs(held), tif="DAY" if session else "OPG")
            ib.placeOrder(c, o)
            ib.sleep(1)
            return {"order": o.orderId, "shares": held}
        return self.call(go)

    def place_stop(self, symbol, qty, stop, trail_pct=None, action="SELL"):
        """A stop for a position (good till cancelled, resting at IBKR): at `stop`, or trailing trail_pct
        percent under the best price from here (starting at `stop`); action "BUY": a short's, above it. Its order id."""
        def go(ib):
            from ib_async import Order, Stock, StopOrder
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            if trail_pct:
                o = Order(action=action, totalQuantity=qty, orderType="TRAIL", trailingPercent=round(trail_pct, 2),
                          trailStopPrice=round(stop, 2), tif="GTC")
            else:
                o = StopOrder(action, qty, round(stop, 2), tif="GTC")
            ib.placeOrder(c, o)
            ib.sleep(1)
            return o.orderId
        return self.call(go)

    def place_manual(self, symbol, action, qty, kind, price, trail_pct, take_profit=None, session=True):
        """The owner's trade from the ticket: the entry (BUY for long, SELL for short) at the market (now; at the open
        outside the session), a limit or a stop at `price`, for the day; its exit legs once it fills: a trailing stop of
        trail_pct percent (IBKR's own, rising with the price for a long, falling with it for a short) and a take-profit
        limit if given, the two one-cancels-the-other, good till cancelled. {"parent", "stop", "target"}: order ids."""
        def go(ib):
            from ib_async import LimitOrder, MarketOrder, Order, Stock, StopOrder
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            if kind == "market":
                parent = MarketOrder(action, qty, tif="DAY" if session else "OPG")
            elif kind == "limit":
                parent = LimitOrder(action, qty, round(price, 2), tif="DAY")
            else:
                parent = StopOrder(action, qty, round(price, 2), tif="DAY")
            parent.orderId, parent.transmit = ib.client.getReqId(), False
            out = "SELL" if action == "BUY" else "BUY"
            oca = f"ticket-{parent.orderId}"
            stop = Order(action=out, totalQuantity=qty, orderType="TRAIL", trailingPercent=round(trail_pct, 2), tif="GTC",
                         parentId=parent.orderId, ocaGroup=oca, ocaType=1)
            if price:
                stop.trailStopPrice = round(price * (1 - trail_pct / 100) if action == "BUY" else price * (1 + trail_pct / 100), 2)
            stop.orderId = ib.client.getReqId()
            legs = [stop]
            target = None
            if take_profit:
                target = LimitOrder(out, qty, round(take_profit, 2), tif="GTC", parentId=parent.orderId, ocaGroup=oca, ocaType=1)
                target.orderId = ib.client.getReqId()
                legs.append(target)
            for o in legs:
                o.transmit = False
            legs[-1].transmit = True
            if not getattr(c, "conId", 0):  # (not a stock IBKR knows by this symbol: an order on it goes nowhere)
                raise OrderRefused(f"אינטראקטיב לא מצא מניה בסימול {symbol}")
            trades = [ib.placeOrder(c, parent)] + [ib.placeOrder(c, o) for o in legs]
            got = self.await_answer(ib, trades, ["ההוראה", "הסטופ הנגרר", "הטייק פרופיט"])
            return {"parent": parent.orderId, "stop": stop.orderId, "target": target.orderId if target else None, **got}
        return self.call(go)

    def place_mentor(self, symbol, action, qty, entry, trail_pct, take_profit=None, stop=None, offset=None):
        """The mentor's trade (1.493; the owner, 01.12.2026): the entry, BUY for a long or SELL to open a short, a
        marketable limit (("limit", price); in the session too since 1.510, IBKR's TRAIL LIMIT needs a limit parent);
        once it fills, a trailing stop of trail_pct percent and a take-profit limit if given (mentor_bracket). IBKR's
        warning that it ignores outsideRth (2109) on the entry outside the session is a refusal; on a leg, it comes back
        as "warn" for the owner to hear. An entry that filled while a leg of it was refused is never lost (1.510): it
        comes back as placed, its stop placed again alone (in the group) when that was the leg refused, and "warn".
        {"parent", "stop", "target", "oca"}: order ids and the bracket's OCA group, and IBKR's answer."""
        def go(ib):
            from ib_async import Stock
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            if not getattr(c, "conId", 0):
                raise OrderRefused(f"אינטראקטיב לא מצא מניה בסימול {symbol}")
            parent, st, target, oca = mentor_bracket(action, qty, entry, trail_pct, take_profit, stop, offset, ib.client.getReqId)
            for o in (parent, st, target):
                if o is not None:
                    o.orderRef = f"mentor:{symbol}"
            legs = [st] + ([target] if target else [])
            trades = [ib.placeOrder(c, parent)] + [ib.placeOrder(c, o) for o in legs]
            names = ["הכניסה", "הסטופ הנגרר", "היעד"]
            try:
                got = self.await_answer(ib, trades, names)
            except OrderRefused as e:
                filled = float(getattr(trades[0].orderStatus, "filled", 0) or 0)
                if not filled:
                    raise
                got = self.leg_refused(ib, c, trades, st, target, oca, filled, trail_pct, stop, offset, symbol, str(e))
                st = got.pop("_stop")
                target = got.pop("_target")
                return {"parent": parent.orderId, "stop": st and st.orderId, "target": target and target.orderId, "oca": oca, **got}
            warned = [n for t, n in zip(trades, names) if ignored_rth(t)]
            if warned and names[0] in warned and entry[0] == "limit" and not float(getattr(trades[0].orderStatus, "filled", 0) or 0):
                for t in trades:
                    try:
                        ib.cancelOrder(t.order)
                    except Exception:
                        pass
                raise OrderRefused("אינטראקטיב התעלמה מ'מחוץ לשעות המסחר' בכניסה (2109): ההוראה בוטלה")
            if warned:
                got["warn"] = f"אינטראקטיב התעלמה מ'מחוץ לשעות המסחר' ב{', '.join(warned)} (2109): הם יפעלו רק בשעות המסחר"
            return {"parent": parent.orderId, "stop": st.orderId, "target": target.orderId if target else None, "oca": oca, **got}
        return self.call(go)

    def leg_refused(self, ib, c, trades, st, target, oca, filled, trail_pct, stop, offset, symbol, said):
        """The mentor's entry filled (`filled` shares) and a leg of it refused (1.510): the stop placed again alone on the
        shares when it was the leg refused (TRAIL LIMIT, in the group); a refused target is only said. Never raises: the
        entry's record must be written. {"status", "confirmed", "note", "warn", "_stop", "_target"}."""
        dead = lambda t: (getattr(t.orderStatus, "status", "") or "") in self.DEAD
        warn = f"{said}."
        if dead(trades[1]):
            st = None
            try:
                o = trail_limit("SELL" if trades[0].order.action == "BUY" else "BUY", filled, trail_pct, stop, offset, oca)
                o.orderId, o.orderRef = ib.client.getReqId(), f"mentor:{symbol}"
                t = ib.placeOrder(c, o)
                self.await_answer(ib, [t], ["הסטופ הנגרר"])
                st = o
                warn += " סטופ נגרר חדש הוצב לבד על המניות שנכנסו"
            except Exception as e:
                warn += f" גם הסטופ הנגרר לבד נכשל ({e}): הפוזיציה בלי סטופ באינטראקטיב, לסגור או להציב ידנית"
        if target is not None and dead(trades[-1]):
            target = None
        return {"status": getattr(trades[0].orderStatus, "status", "") or "", "confirmed": True, "note": said, "warn": warn,
                "_stop": st, "_target": target}

    def place_trail(self, symbol, action, qty, trail_pct, stop, offset, oca=None):
        """A mentor position's trailing stop alone (its bracket's lost: an entry cancelled after part of it filled),
        TRAIL LIMIT as the bracket's, in the bracket's OCA group when it still has one. Its order id."""
        def go(ib):
            from ib_async import Stock
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            o = trail_limit(action, qty, trail_pct, stop, offset, oca)
            o.orderId, o.orderRef = ib.client.getReqId(), f"mentor:{symbol}"
            t = ib.placeOrder(c, o)
            self.await_answer(ib, [t], ["הסטופ הנגרר"])
            return o.orderId
        return self.call(go)

    def exit_order(self, symbol, action, qty, limit=None, oca=None):
        """The mentor's way out (1.496): at the market for the day (limit None), or a marketable limit that fills
        outside the regular session (outsideRth). oca: the bracket's group, joined with ocaType 2, so the stop and the
        target stay on the position till the exit fills, and its fill takes as many shares off them. IBKR's answer
        checked: a refusal raises OrderRefused, nothing changed. {"id", "status", "confirmed", "note"}."""
        def go(ib):
            from ib_async import Stock
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            o = exit_limit(action, qty, limit, oca)
            o.orderId, o.orderRef = ib.client.getReqId(), f"mentor:{symbol}"
            t = ib.placeOrder(c, o)
            got = self.await_answer(ib, [t], ["היציאה"])
            if limit is not None and ignored_rth(t) and not float(getattr(t.orderStatus, "filled", 0) or 0):
                try:
                    ib.cancelOrder(o)
                except Exception:
                    pass
                raise OrderRefused("אינטראקטיב התעלמה מ'מחוץ לשעות המסחר' ביציאה (2109): היא בוטלה, הסטופ נשאר")
            return {"id": o.orderId, **got}
        return self.call(go)

    DEAD = ("Cancelled", "ApiCancelled", "Inactive")
    UNANSWERED = ("PendingSubmit", "ApiPending", "")

    @classmethod
    def await_answer(cls, ib, trades, names, seconds=5.0):
        """IBKR's answer to orders just placed (the owner, 24.11.2026: "I fill everything in and press buy, the system
        says it was sent, and no order exists at IBKR": the orders were sent and never looked at again, so one IBKR
        refused a moment later was told as sent). Waits up to `seconds` for the entry (trades[0]) to be taken or
        refused. Refused, the entry or one of its legs: nothing of it is left resting, and OrderRefused says which
        and IBKR's own reason. {"status": the entry's, "confirmed": it was taken, "note": IBKR's last word on it}."""
        why = lambda t: next((e.message for e in reversed(getattr(t, "log", None) or [])
                              if getattr(e, "errorCode", 0) and getattr(e, "message", "")), "")
        status = lambda t: getattr(t.orderStatus, "status", "") or ""
        for _ in range(int(seconds / 0.5)):
            ib.sleep(0.5)
            if any(status(t) in cls.DEAD for t in trades) or status(trades[0]) not in cls.UNANSWERED:
                break
        bad = next(((t, n) for t, n in zip(trades, names) if status(t) in cls.DEAD), None)
        if bad is not None:
            filled = float(getattr(trades[0].orderStatus, "filled", 0) or 0)
            for t in trades:  # (what of it still rests goes with it: never an entry without its stop, nor a stop alone)
                if status(t) not in cls.DEAD + ("Filled",) and not (filled and t is not trades[0]):
                    try:
                        ib.cancelOrder(t.order)
                    except Exception:
                        pass
            said = why(bad[0]) or f"בלי הסבר ({status(bad[0])})"
            if filled and bad[0] is not trades[0]:
                raise OrderRefused(f"ההוראה התמלאה ({filled:g} מניות), אבל {bad[1]} נדחה: {said}. הפוזיציה בחשבון בלי ההגנה הזאת")
            raise OrderRefused(f"{bad[1]} נדחה באינטראקטיב: {said}")
        return {"status": status(trades[0]), "confirmed": status(trades[0]) not in cls.UNANSWERED, "note": why(trades[0])}

    def place_guarded(self, symbol, action, qty, guard):
        """The four's entry (big4.py): a market order for the day, BUY for a long or SELL for a short, with a stop order
        behind it at `guard` (the other way, for the day), sent as one so the position is never without its stop.
        {"parent", "stop"}: the two order ids."""
        def go(ib):
            from ib_async import MarketOrder, Stock, StopOrder
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            parent = MarketOrder(action, qty, tif="DAY")
            parent.orderId, parent.transmit = ib.client.getReqId(), False
            stop = StopOrder("SELL" if action == "BUY" else "BUY", qty, round(guard, 2), tif="DAY", parentId=parent.orderId)
            stop.orderId, stop.transmit = ib.client.getReqId(), True
            ib.placeOrder(c, parent)
            ib.placeOrder(c, stop)
            ib.sleep(2)
            return {"parent": parent.orderId, "stop": stop.orderId}
        return self.call(go)

    def market(self, symbol, action, qty):
        """A plain market order for the day (BUY / SELL qty shares): its order id."""
        def go(ib):
            from ib_async import MarketOrder, Stock
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            o = MarketOrder(action, qty, tif="DAY")
            ib.placeOrder(c, o)
            ib.sleep(0.5)
            return o.orderId
        return self.call(go)

    def buy(self, symbol, qty, session):
        """A plain buy of qty shares at the market: now during the session, at the next open otherwise. Its order id."""
        def go(ib):
            from ib_async import MarketOrder, Stock
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            o = MarketOrder("BUY", qty, tif="DAY" if session else "OPG")
            ib.placeOrder(c, o)
            ib.sleep(1)
            return o.orderId
        return self.call(go)

    def add_order(self, symbol, action, qty, limit, session=True, exchange=None, currency="USD"):
        """The owner's add: BUY (a long) or SELL (a short) qty shares as a limit at `limit`, a little past the price now:
        filled at once at the market's price, never far past it; for the day (outside the session: the next one's). Its
        order id."""
        def go(ib):
            from ib_async import LimitOrder, Stock
            # (a European fund, the portfolio bot's: routed smart, on its home exchange, in its own currency)
            c = Stock(symbol, "SMART", currency, primaryExchange=exchange) if exchange else Stock(symbol, "SMART", currency)
            ib.qualifyContracts(c)
            o = LimitOrder(action, qty, round(limit, 2), tif="DAY")
            ib.placeOrder(c, o)
            ib.sleep(1)
            return o.orderId
        return self.call(go)

    def resize_stops(self, symbol, qty, long=True, only=None, skip=None):
        """The stops resting on a position (sells for a long, buys for a short), and its bracket's take-profit, to qty
        shares (a position grown by the owner: its stop covers all of it). only: just these order ids (one book's own,
        when the owner and Atlas share the stock); skip: all but these. How many were changed."""
        only, skip = set(only or ()), set(skip or ())

        def go(ib):
            n = 0
            side = "SELL" if long else "BUY"
            for t in ib.openTrades():
                o = t.order
                if (only and o.orderId not in only) or o.orderId in skip:
                    continue
                if yh(t.contract.symbol) == symbol and o.action == side and (
                        o.orderType in ("STP", "TRAIL", "STP LMT", "TRAIL LIMIT") or (o.orderType == "LMT" and getattr(o, "parentId", 0))):
                    o.totalQuantity = qty
                    ib.placeOrder(t.contract, o)
                    n += 1
            return n
        return self.call(go)

    def sell_at_open(self, symbol, qty):
        def go(ib):
            from ib_async import MarketOrder, Stock
            c = Stock(ib_sym(symbol), "SMART", "USD")
            ib.qualifyContracts(c)
            o = MarketOrder("SELL", qty, tif="OPG")
            ib.placeOrder(c, o)
            ib.sleep(1)
            return o.orderId
        return self.call(go)
