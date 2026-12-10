"""1.533, the owner's yes (10.12.2026: "כן, תפתח כרטיס מחקר על ההודעות בלילה"): his messages that come while the US
market is closed, in the SHADOW. Since 06.12.2026 Nasdaq and NYSE Arca trade 21:00-04:00 New York (23x5) and IBKR says
its "outside RTH" reaches it; the live path still queues such a message for the pre-market (04:00 New York). Here,
beside each one: IBKR's quote of its ETF within minutes of his message (does IBKR show a night price at all, how wide),
the price a night order WOULD have paid (the ask for a buy, the bid for a sale), against the price the 04:00 order DID
pay. Never an order: it only reads IBKR's quote and the orders' own records.

The team's review (09.12.2026) before it: a software stop at night was blocked (whipsaw on thin quotes, a double sale
from re-routing, nobody watching during the 23:45 restart); his explicit messages at night were the one candidate, and
only through this card, then a paper test, then the owner's yes.

The verdict rule (set before its data, STATUS.md 1.533), on his messages in the night session (21:00-04:00 New York,
Sunday to Thursday nights) that the 04:00 order executed:
  - at least MIN_ROWS of them with IBKR's bid and ask at his message, over at least MIN_DAYS days;
  - IBKR showed a night bid and ask for at least COVER of the night messages (less: IBKR gives us no night price, and
    nothing is traded at night: "no");
  - at most NOT_DONE of the night messages not executed at 04:00 (more: their outcome is unknown here: "look");
  - the night price beat the 04:00 price by GAIN % or more of the amount on average, and by 0 or more at the median:
    "go" = the owner is asked about a paper test of night orders. Never live by itself. Otherwise "no"."""
import datetime as dt
import logging
import statistics
import threading
import time

from .marketdays import is_trading_day

log = logging.getLogger(__name__)

KEY = "mentor_night"
KINDS = ("enter", "exit", "reduce")
CAPTURE_FOR = 600  # seconds after his message its night quote is tried, every TRY_EVERY
TRY_EVERY = 30
SETTLE_FOR = 4 * 86400  # a row the 04:00 order hasn't settled by then: closed as unsettled
MIN_ROWS, MIN_DAYS, COVER, GAIN, NOT_DONE = 20, 14, 0.8, 0.10, 0.25
KEEP = 500
LIVE = ("queued", "go", "running")  # (the signal still on its way to the 04:00 order)


def _ny():
    from .mentor import a_ny
    return a_ny()


def window(ts):
    """Which part of the night a moment is in, New York time: "night" (the exchanges' night session, 21:00-04:00, of a
    trading day: Sunday 21:00 to Friday 04:00, a holiday's evening opens the next day's), "early" (20:00-21:00, Sunday
    18:00-21:00: IBKR's EARLY session, alternative venues and limits only), "none" (no session: Friday night, the
    weekend, a holiday), "other" (an early-close day's evening)."""
    t = dt.datetime.fromtimestamp(ts, _ny())
    d, hm = t.date(), (t.hour, t.minute)
    nxt = d + dt.timedelta(days=1)
    if hm >= (21, 0):
        return "night" if is_trading_day(nxt) else "none"
    if hm < (4, 0):
        return "night" if is_trading_day(d) else "none"
    if hm >= (20, 0) or (t.weekday() == 6 and hm >= (18, 0)):
        return "early" if is_trading_day(nxt) else "none"
    return "other" if is_trading_day(d) else "none"


def gain_pct(action, would, did):
    """How much the night price beat the 04:00 one, in % of the amount: a buy cheaper at night, a sale dearer."""
    if not would or not did:
        return None
    return round(((did - would) if action == "BUY" else (would - did)) / would * 100, 4)


class Night:
    """The card's record (atlas_kv "mentor_night"): each night message, IBKR's quote at it, and the 04:00 order's price."""

    def __init__(self, m):
        self.m = m
        self.a = m.a
        self.lock = threading.Lock()
        self.tried = {}  # {signal id: when its quote was last tried}
        self.bars = None  # (an underlying's 5-minute bars, [(ts, high, low)]; Yahoo's by default, the tests put their own)

    def _state(self):
        st = self.a._get(KEY, None)
        return st if isinstance(st, dict) and isinstance(st.get("rows"), list) else {"rows": []}

    def _save(self, st):
        st["rows"] = st["rows"][-KEEP:]
        self.a._set(KEY, st)

    def tick(self, now=None):
        """poll()'s, every few seconds at any hour: a new queued message of his kept; its quote tried; a row whose 04:00
        order has filled settled. Never an order."""
        now = now or time.time()
        sigs = self.m._state()["signals"]
        with self.lock:
            st = self._state()
            have = {r["id"] for r in st["rows"]}
            new = [s for s in sigs.values() if s.get("id") not in have and s.get("kind") in KINDS and s.get("symbol")
                   and s.get("status") == "queued" and s.get("why") == self.m.QUEUED and now - s["ts"] <= CAPTURE_FOR]
            for s in new:
                st["rows"].append(self._row(s))
            if new:
                self._save(st)
            todo = [dict(r) for r in st["rows"] if not r.get("closed")]
        for r in todo:
            got = {}
            try:
                if not r.get("q_done"):
                    got = self._quote(r, now)
                else:
                    got = self._settle(r, sigs.get(r["id"]), now)
            except Exception as e:
                log.warning("mentor night %s: %s", r.get("id"), e)
            if got:
                with self.lock:
                    st = self._state()
                    x = next((y for y in st["rows"] if y["id"] == r["id"]), None)
                    if x is not None:
                        x.update(got)
                        self._save(st)

    @staticmethod
    def _row(s):
        ref = s.get("ref") or {}
        return {"id": s["id"], "ts": s["ts"], "kind": s["kind"], "symbol": s["symbol"], "asset": s.get("asset"),
                "side": s.get("side"), "under_symbol": s.get("under_symbol"), "under": ref.get("under"),
                "stop": s.get("stop"), "stop_pts": s.get("stop_pts"), "what": (s.get("what") or "")[:200],
                "text": (s.get("text") or "")[:400], "window": window(s["ts"])}

    def _quote(self, r, now):
        """IBKR's quote of the ETF within CAPTURE_FOR of his message: the first with a bid and an ask; else, at the end,
        the last price alone ("last_only") or none. Whether the gateway was there at all, kept apart ("no_gw")."""
        if now - self.tried.get(r["id"], 0) < TRY_EVERY and now - r["ts"] < CAPTURE_FOR:
            return {}
        self.tried[r["id"]] = now
        gw = self.a.ibkr
        up = gw is not None and getattr(gw, "connected", lambda: False)()
        q = self.m._ibkr_quote(r["symbol"], now) if up else None
        got = {"gw_seen": True} if up else {}
        if q and q.get("bid") and q.get("ask"):
            mid = (q["bid"] + q["ask"]) / 2
            return {**got, "q": {"bid": q["bid"], "ask": q["ask"], "last": q.get("last"), "price": q.get("price"),
                                 "ts": q.get("ts"), "at": now, "spread_bp": round((q["ask"] - q["bid"]) / mid * 1e4, 1)},
                    "q_done": True}
        if q and q.get("price"):
            got["q_part"] = {"price": q["price"], "last": q.get("last"), "ts": q.get("ts"), "at": now}
        if now - r["ts"] >= CAPTURE_FOR:
            part = got.get("q_part") or r.get("q_part")
            got.update(q_done=True, q=None, last_only=bool(part), no_gw=not (r.get("gw_seen") or got.get("gw_seen")))
        return got

    def _did(self, s):
        """The 04:00 order's price: (action, price, shares) once it filled; None while not yet; "no" when it never will."""
        orders = (self.a._get("ibkr", {"orders": {}}) or {}).get("orders") or {}
        if s["kind"] == "enter":
            o = orders.get((s.get("result") or {}).get("order"))
            if not o:
                return "no" if s["status"] == "done" else None
            if (o.get("filled") or 0) > 0 and o.get("entry"):
                return ("BUY" if o.get("side") != "short" else "SELL", float(o["entry"]), float(o["filled"]))
            return "no" if o.get("status") in ("cancelled", "expired", "error", "closed") else None
        outs = [o for o in orders.values() if o.get("exit_by") == s["id"] and o.get("exit") and (o.get("filled") or 0) > 0]
        if outs:
            n = sum(float(o["filled"]) for o in outs)
            px = sum(float(o["exit"]) * float(o["filled"]) for o in outs) / n
            return ("SELL" if outs[0].get("side") != "short" else "BUY", round(px, 4), n)
        if s["status"] == "done" and not (s.get("result") or {}).get("sold"):
            return "no"
        return None

    def _settle(self, r, s, now):
        if s is None:
            return {"closed": "gone", "settled": now}
        if s["status"] in LIVE:
            return {"closed": "unsettled", "settled": now} if now - r["ts"] > SETTLE_FOR else {}
        did = self._did(s) if s["status"] == "done" else "no"
        if did is None:
            return {"closed": "unsettled", "settled": now} if now - r["ts"] > SETTLE_FOR else {}
        if did == "no":
            return {"closed": "not_done", "why": (s.get("why") or s["status"])[:200], "settled": now}
        action, px, n = did
        q = r.get("q") or {}
        would = q.get("ask") if action == "BUY" else q.get("bid")
        out = {"closed": "done", "action": action, "did": px, "shares": n, "would": would, "settled": now,
               "did_at": (s.get("done") or s.get("started"))}
        if would:
            g = gain_pct(action, would, px)
            out.update(gain=g, gain_usd=round(g / 100 * would * n, 2))
        if s["kind"] == "enter":
            out["his_stop_night"] = self._crossed(r, s, out["did_at"] or now)
        return out

    def _crossed(self, r, s, until):
        """Whether his stop (his underlying's level) was crossed between his message and the 04:00 order: a night order
        would have been in a trade he was stopped out of. None when it can't be told."""
        stop = r.get("stop")
        if not stop and r.get("stop_pts") and r.get("under"):
            stop = r["under"] - r["stop_pts"] if r.get("side") != "short" else r["under"] + r["stop_pts"]
        if not stop or r.get("asset") != "proxy" or not r.get("under_symbol"):
            return None
        try:
            bars = (self.bars or _bars)(r["under_symbol"])
        except Exception as e:
            log.warning("mentor night bars %s: %s", r.get("under_symbol"), e)
            return None
        from .mentor import his_px
        seen = [(his_px(r["under_symbol"], h), his_px(r["under_symbol"], lo)) for t, h, lo in bars if r["ts"] <= t <= until]
        if not seen:
            return None
        return min(lo for _, lo in seen) <= stop if r.get("side") != "short" else max(h for h, _ in seen) >= stop

    def view(self, now=None):
        now = now or time.time()
        with self.lock:
            rows = list(self._state()["rows"])
        night = [r for r in rows if r.get("window") == "night"]
        judged = [r for r in night if r.get("q_done") and not r.get("no_gw")]
        quoted = [r for r in judged if r.get("q")]
        comp = [r for r in quoted if r.get("gain") is not None]
        nd = [r for r in night if r.get("closed") == "not_done"]
        g = [r["gain"] for r in comp]
        days = (now - min(r["ts"] for r in night)) / 86400 if night else 0
        cover = len(quoted) / len(judged) if judged else None
        mean = round(statistics.mean(g), 3) if g else None
        med = round(statistics.median(g), 3) if g else None
        nd_share = len(nd) / len(night) if night else 0
        verdict = "collecting"
        if days >= MIN_DAYS and len(judged) >= MIN_ROWS and cover is not None and cover < COVER:
            verdict = "no"
        elif days >= MIN_DAYS and len(comp) >= MIN_ROWS:
            verdict = "look" if nd_share > NOT_DONE else "go" if mean >= GAIN and med >= 0 else "no"
        sp = [r["q"]["spread_bp"] for r in quoted if r["q"].get("spread_bp") is not None]
        return {"rows": list(reversed(rows))[:20], "messages": len(rows), "night": len(night), "quoted": len(quoted),
                "judged": len(judged), "comparable": len(comp), "not_done": len(nd),
                "cover": round(cover, 3) if cover is not None else None, "mean": mean, "median": med,
                "gain_usd": round(sum(r.get("gain_usd") or 0 for r in comp), 2),
                "stopped_at_night": sum(1 for r in comp if r.get("his_stop_night")),
                "spread_bp": round(statistics.median(sp), 1) if sp else None,
                "early": sum(1 for r in rows if r.get("window") == "early"),
                "none": sum(1 for r in rows if r.get("window") == "none"),
                "days": round(days, 1), "verdict": verdict,
                "rule": {"rows": MIN_ROWS, "days": MIN_DAYS, "cover": COVER, "gain": GAIN, "not_done": NOT_DONE}}


def _bars(ysym):
    """An underlying's 5-minute bars of the last days from Yahoo: [(ts, high, low)]."""
    from .mentor import _chart
    res = _chart(ysym, "range=5d&interval=5m&includePrePost=true")
    q = res["indicators"]["quote"][0]
    return [(t, float(q["high"][i]), float(q["low"][i])) for i, t in enumerate(res.get("timestamp") or [])
            if q["high"][i] is not None and q["low"][i] is not None]
