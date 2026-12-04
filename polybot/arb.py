"""Structural arbitrage, in the shadow (the owner, 04.12.2026, with an outside advisor's plan: "an engine of structural
and logical arbitrage; shadow first; after 48 hours, if opportunities survive a second with a net profit, real money").

The research zone's hourly scan (papertests.arb_scan) already prices every negative-risk set once an hour. This one
watches the sets and the deadline ladders close to a profit every ARB_POLL seconds, on the real books, and asks what
the advisor asked: does an opportunity seen from here still stand 1 and 3 seconds later?

A chaos review of the plan on the live data (16,726 events, 04.12.2026) changed it before a line was written:
- A, a negative-risk set: every No bought (payout n-1, turned into dollars at once by Polymarket's converter: no money
  locked) is kept; every Yes only where the outcomes provably cover every result (an "Other" leg), never in an event
  that can still add outcomes: all 38 Yes "sets" over 1.5c on 04.12 were placeholders of augmented events.
- B, deadlines ("X by March 31, 2027?" against "X by June 30, 2027?"): No on the earlier and Yes on the later pays at
  least $1 only when both ask the same thing. Only "by/before <date>" with its year, the same question and the same
  rules apart from the dates, no "created after this market" clause, the earlier deadline a day or more away. All 117
  naive "violations" found on 04.12 were phantoms ("through" a date runs the other way, Gamma's endDate is not the
  deadline, a date without a year); the one real one paid 0.6c. Logged here only: never real money.
- A quote that survives a poll of every 30 s is mostly one that isn't real (the real ones are taken in milliseconds), so
  "survived 1 s" alone can't open real money: the card's rule (set 04.12.2026, before any of its data) asks for real
  size, depth, both rechecks, weeks, dollars a month and a year's return on the money locked, and a human reading of
  the best ten.

ARB_SHADOW is a constant of the code: nothing here can place an order. A real-money path (least liquid leg first,
fill-and-kill, complete or unwind) is built only after a GO, with the owner's word.
"""

import datetime as dt
import json
import logging
import math
import re
import threading
import time

log = logging.getLogger("polybot.arb")

ARB_SHADOW = True  # (no order of any kind from here; see the module's note)
ARB_MIN_EDGE = 0.015  # $ a set (or a pair) after the taker fees, at least
ARB_MAX_USD = 25.0  # $ of an opportunity's legs, at most (the size it is judged at)
ARB_DAILY_CAP = 150.0  # (for the real-money path, if it is ever built)
ARB_DEPTH_X = 2.0  # every leg: this many times the size at or better than the price reached
ARB_POLL = 30
ARB_UNIVERSE_EVERY = 1800
ARB_WATCH = 0.03  # a structure on the watch list: Gamma's prices within this of a profit
ARB_WATCH_TOKENS = 600
ARB_SAME = 1800  # the same opportunity seen again within this: one opportunity
ARB_MAX_LEGS = 40
ARB_MIN_DAYS_T1 = 1.0  # B: the earlier deadline at least this far away
RECHECKS = (1.0, 3.0)
# the card (set 04.12.2026, before its data: the chaos review's rule, the hourly scan's thresholds)
CARD_START = 1796428800.0  # 05.12.2026 00:00 UTC
CARD_DAYS = 28
CARD_LOOK_HOURS = 48  # the owner's first look
GO_COUNT = 20
GO_WEEKS = 3
GO_MIN_USD = 10.0
GO_MONTH = 50.0
GO_APR = 15.0
GO_TOP_SHARE = 0.30

SCHEMA = """
CREATE TABLE IF NOT EXISTS arb_opportunities (id INTEGER PRIMARY KEY, ts REAL, kind TEXT, event_id TEXT, title TEXT,
    legs_json TEXT, gross_edge REAL, net_edge REAL, sets REAL, max_size_usd REAL, book_depth_ok INTEGER, lock_days REAL,
    apr REAL, key TEXT, last REAL, seen INTEGER, net_1s REAL, net_3s REAL, survived_1s INTEGER, survived_3s INTEGER);
CREATE INDEX IF NOT EXISTS arb_opportunities_ts ON arb_opportunities (ts);
CREATE INDEX IF NOT EXISTS arb_opportunities_key ON arb_opportunities (key);
CREATE TABLE IF NOT EXISTS arb_polls (day TEXT PRIMARY KEY, polls INTEGER, watched INTEGER, best REAL);
"""

_MON = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
_MONRE = "|".join(_MON) + "|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec"
_BY = re.compile(rf"\b(?:by|before)\s+(?:the\s+)?(?:(?:end\s+of\s+)?({_MONRE})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})"
                 rf"|(?:the\s+)?end\s+of\s+(\d{{4}})|(\d{{4}}))\b", re.I)
_OTHERWAY = re.compile(r"\b(through|thru|until|till|on|between|above|below|at least|after|from|during|in)\s+"
                       rf"(?:the\s+)?(?:{_MONRE}|\d{{4}}|q[1-4])", re.I)
_DATES = re.compile(rf"\b(?:{_MONRE})\.?(?:\s+\d{{1,2}}(?:st|nd|rd|th)?)?(?:,?\s+\d{{4}})?\b|\b\d{{4}}\b|\b\d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?\b", re.I)
_CREATION = re.compile(r"creation of this market|after this market was created|market'?s creation", re.I)


def fee(fs, p):
    """A taker's fee a share at price p, by the market's feeSchedule: rate x (p(1-p))^exponent (none: 0)."""
    fs = fs or {}
    try:
        rate, ex = float(fs.get("rate") or 0), float(fs.get("exponent") or 1)
    except (TypeError, ValueError):
        return 0.0
    return rate * (p * (1 - p)) ** ex if 0 < p < 1 else 0.0


def deadline(question):
    """B: the deadline a "by/before <date>" question names, with its year (UTC end of that day), or None. Questions that
    run the other way ("through", "on", "between", ...) or name no year: None."""
    q = question or ""
    if _OTHERWAY.search(q):
        return None
    m = _BY.search(q)
    if not m:
        return None
    mon, day, year, end_year, bare_year = m.groups()
    try:
        if mon:
            k = next(i for i, n in enumerate(_MON) if n.startswith(mon.lower()[:3]))
            d = dt.datetime(int(year), k + 1, int(day), 23, 59, tzinfo=dt.timezone.utc)
        else:
            d = dt.datetime(int(end_year or bare_year), 12, 31, 23, 59, tzinfo=dt.timezone.utc)
    except (ValueError, StopIteration):
        return None
    return d.timestamp(), q[:m.start()] + "<D>" + q[m.end():]


def _tokens(m):
    try:
        yes, no = json.loads(m["clobTokenIds"])
        return str(yes), str(no)
    except (TypeError, ValueError, KeyError):
        return None


def _num(x, default=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _usable(m):
    """A market whose orders can be taken now: open, accepting orders, no in-play delay, no resolution under way."""
    if m.get("closed") or not m.get("acceptingOrders") or (_num(m.get("secondsDelay"), 0) or 0) > 0:
        return False
    st = str(m.get("umaResolutionStatuses") or "").lower()
    return not ("proposed" in st or "disputed" in st)


def _least(m):
    return max(5.0, _num(m.get("orderMinSize"), 5.0) or 5.0)


def structures(e, now):
    """What an event offers: [{kind, event_id, title, legs: [{token, fee, least, name, gamma_ask}], payout, lock_end}]."""
    out = []
    ms = [m for m in (e.get("markets") or []) if not m.get("closed")]
    eid, title = str(e.get("id") or e.get("slug") or ""), e.get("title") or ""
    try:
        end = dt.datetime.fromisoformat((e.get("endDate") or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        end = None
    if e.get("negRisk"):
        if 2 <= len(ms) <= ARB_MAX_LEGS and all(_usable(m) for m in ms):
            legs_no, legs_yes = [], []
            for m in ms:
                t = _tokens(m)
                bid, ask = _num(m.get("bestBid")), _num(m.get("bestAsk"))
                if not t or bid is None or ask is None:
                    legs_no = legs_yes = None
                    break
                name = m.get("groupItemTitle") or m.get("question") or ""
                legs_yes.append({"token": t[0], "fee": m.get("feeSchedule"), "least": _least(m), "name": name, "gamma_ask": ask})
                legs_no.append({"token": t[1], "fee": m.get("feeSchedule"), "least": _least(m), "name": name, "gamma_ask": 1 - bid if bid > 0 else 1.0})
            if legs_no:
                # (every No: n-1 at least whatever wins, even in an event that can add outcomes; turned into dollars at once)
                out.append({"kind": "no", "event_id": eid, "title": title, "legs": legs_no, "payout": len(legs_no) - 1.0, "lock_end": None})
                covered = any(m.get("negRiskOther") or re.match(r"^\s*other\b", str(m.get("groupItemTitle") or ""), re.I) for m in ms)
                if covered and not e.get("negRiskAugmented") and end and end > now:
                    out.append({"kind": "yes", "event_id": eid, "title": title, "legs": legs_yes, "payout": 1.0, "lock_end": end})
        return out
    # B: a ladder of deadlines in one event, the same question and the same rules apart from the dates
    groups = {}
    for m in ms:
        if not _usable(m):
            continue
        d = deadline(m.get("question"))
        t = _tokens(m)
        rules, created = _rules(m)
        if not d or not t or created:
            continue
        groups.setdefault((d[1].lower(), rules), []).append((d[0], m, t))
    for (_, _), xs in groups.items():
        xs.sort(key=lambda x: x[0])
        for i in range(len(xs)):
            for j in range(i + 1, len(xs)):
                (t1, m1, k1), (t2, m2, k2) = xs[i], xs[j]
                if t2 <= t1 or t1 - now < ARB_MIN_DAYS_T1 * 86400:
                    continue
                bid1, ask2 = _num(m1.get("bestBid")), _num(m2.get("bestAsk"))
                if bid1 is None or ask2 is None:
                    continue
                out.append({"kind": "mono", "event_id": eid, "title": title, "payout": 1.0, "lock_end": t1, "t1": t1, "t2": t2,
                            "legs": [{"token": k1[1], "fee": m1.get("feeSchedule"), "least": _least(m1), "name": "No: " + (m1.get("question") or ""),
                                      "gamma_ask": 1 - bid1 if bid1 > 0 else 1.0},
                                     {"token": k2[0], "fee": m2.get("feeSchedule"), "least": _least(m2), "name": "Yes: " + (m2.get("question") or ""),
                                      "gamma_ask": ask2}]})
    return out


def _rules(m):
    """A market's rules apart from the dates (a fingerprint), and whether they count from the market's own creation."""
    if "rules" in m:
        return m["rules"], m.get("created_clause", False)
    desc = m.get("description") or ""
    return hash(_DATES.sub("<D>", desc.lower())), bool(_CREATION.search(desc))


def gamma_net(s):
    """A structure's profit a set by Gamma's best prices (the watch list's screen), after the fees."""
    return s["payout"] - sum(x["gamma_ask"] + fee(x["fee"], x["gamma_ask"]) for x in s["legs"])


def _walk(asks, q):
    """Buying q shares up the asks [(price, size)] low to high: (cost, fees as a function is the caller's, the dearest
    price reached, [(price, shares)] taken), or None when the book hasn't q."""
    left, cost, took = q, 0.0, []
    for p, sz in asks:
        if left <= 1e-9:
            break
        n = min(left, sz)
        if n > 0:
            took.append((p, n))
            cost += p * n
            left -= n
    if left > 1e-9:
        return None
    return cost, took[-1][0], took


def priced(s, books, q=None):
    """A structure on the real books (token -> asks [(price, size)] low to high): the size it is judged at (as many sets
    as ARB_MAX_USD buys, every leg at its least, halved while the profit isn't there), its profit a set after the fees,
    the top-of-book edge, and whether every leg has ARB_DEPTH_X times the size at or better than the price reached.
    None when a book is missing or too thin for the least size."""
    asks = [books.get(x["token"]) for x in s["legs"]]
    if any(not a for a in asks):
        return None
    top = sum(a[0][0] for a in asks)
    least = max(max(x["least"], math.ceil(1.0 / max(a[0][0], 0.001))) for x, a in zip(s["legs"], asks))
    fixed = q is not None
    if q is None:
        q = math.floor(ARB_MAX_USD / max(top, 0.01))
    best = None
    while q >= least - 1e-9:
        ws = [_walk(a, q) for a in asks]
        if any(w is None for w in ws):
            if fixed:
                return None
            q = math.floor(q / 2)
            continue
        cost = sum(w[0] for w in ws)
        fees = sum(sum(fee(x["fee"], p) * n for p, n in w[2]) for x, w in zip(s["legs"], ws))
        net = s["payout"] - (cost + fees) / q
        depth = all(sum(sz for p, sz in a if p <= w[1] + 1e-9) >= ARB_DEPTH_X * q - 1e-9 for a, w in zip(asks, ws))
        best = {"sets": q, "cost": round(cost + fees, 4), "net": net, "gross": s["payout"] - top, "depth_ok": depth,
                "worst": [w[1] for w in ws]}
        if fixed or net >= ARB_MIN_EDGE:
            return best
        q = math.floor(q / 2)
    return best


def asks_of(book):
    """A CLOB book's asks [(price, size)], low to high."""
    out = []
    for x in (book or {}).get("asks") or []:
        p, sz = _num(x.get("price")), _num(x.get("size"))
        if p and sz and 0 < p < 1:
            out.append((p, sz))
    return sorted(out)


class Arb:
    def __init__(self, tests):
        self.T = tests
        self.db, self.lock = tests.db, tests.lock
        with self.lock:
            self.db.executescript(SCHEMA)
            self.db.commit()
        self.universe, self.watch = [], []
        self.status = {}
        self._universe_at = 0.0

    # --- the universe: Gamma's events, every ARB_UNIVERSE_EVERY ---
    def refresh(self, now, events=None):
        if events is None:
            events = self._gamma_events()
            if events is None:
                return False
        U = []
        for e in events:
            try:
                U.extend(structures(e, now))
            except Exception:
                log.exception("arb: an event")
        U.sort(key=lambda s: -gamma_net(s))
        watch, n = [], 0
        for s in U:
            if gamma_net(s) < ARB_MIN_EDGE - ARB_WATCH or n + len(s["legs"]) > ARB_WATCH_TOKENS:
                continue
            watch.append(s)
            n += len(s["legs"])
        self.universe, self.watch = U, watch
        self._universe_at = now
        self.status.update(universe=len(U), watch=len(watch), tokens=n, refreshed=now,
                           kinds={k: sum(1 for s in U if s["kind"] == k) for k in ("no", "yes", "mono")})
        return True

    def _gamma_events(self):
        from .papertests import GAMMA, ARB_PAGES, _collector_resting
        events, cur = [], None
        for _ in range(ARB_PAGES):
            with _collector_resting():
                d = self.T.get(f"{GAMMA}/events/keyset?active=true&closed=false&limit=500" + (f"&after_cursor={cur}" if cur else ""), gz=True)
                if not d:
                    return None if not events else events
                page = d.get("events") or []
                for e in page:  # (only what a structure needs: a page is megabytes; the rules kept as a fingerprint)
                    ms = []
                    for m in e.get("markets") or []:
                        x = {k: m.get(k) for k in ("question", "groupItemTitle", "closed", "acceptingOrders", "secondsDelay", "umaResolutionStatuses",
                                                    "orderMinSize", "clobTokenIds", "bestBid", "bestAsk", "feeSchedule", "negRiskOther")}
                        if not e.get("negRisk"):
                            x["rules"], x["created_clause"] = _rules(m)
                        ms.append(x)
                    events.append({k: e.get(k) for k in ("id", "slug", "title", "negRisk", "negRiskAugmented", "endDate")} | {"markets": ms})
                cur = d.get("next_cursor")
                d = page = None
            if not cur:
                break
        return events

    # --- the poll: the watch list on the real books, every ARB_POLL ---
    def books(self, tokens):
        from .papertests import CLOB
        out = {}
        toks = list(dict.fromkeys(tokens))
        for i in range(0, len(toks), 100):
            for b in self.T.get(f"{CLOB}/books", [{"token_id": t} for t in toks[i:i + 100]], timeout=30) or []:
                out[str(b.get("asset_id"))] = asks_of(b)
        return out

    def poll(self, now, books=None, recheck=True):
        if not self.watch:
            return 0
        if books is None:
            books = self.books([x["token"] for s in self.watch for x in s["legs"]])
        found, best = 0, None
        for s in self.watch:
            r = priced(s, books)
            if not r:
                continue
            best = r["net"] if best is None else max(best, r["net"])
            if r["net"] < ARB_MIN_EDGE:
                continue
            oid = self.record(s, r, now)
            if oid:
                found += 1
                if recheck:
                    for after in RECHECKS:
                        threading.Timer(after, self._recheck, args=(oid, s, r["sets"], after)).start()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        with self.lock:
            self.db.execute("INSERT INTO arb_polls VALUES (?,1,?,?) ON CONFLICT(day) DO UPDATE SET polls=polls+1, watched=MAX(watched, excluded.watched), "
                            "best=MAX(COALESCE(best,-9), COALESCE(excluded.best,-9))", (day, len(self.watch), best))
            self.db.commit()
        self.status.update(polled=now, found=found)
        return found

    def record(self, s, r, now):
        """An opportunity, once: seen again within ARB_SAME it is the same one (its last sighting and count kept)."""
        key = s["kind"] + ":" + ",".join(sorted(x["token"][-16:] for x in s["legs"]))
        lock_days = 1.0 if s["kind"] == "no" else max(1.0, ((s.get("lock_end") or now) - now) / 86400)
        apr = r["net"] / max(r["cost"] / r["sets"], 1e-9) / lock_days * 365 * 100
        with self.lock:
            row = self.db.execute("SELECT id FROM arb_opportunities WHERE key=? AND last > ? ORDER BY id DESC LIMIT 1", (key, now - ARB_SAME)).fetchone()
            if row:
                self.db.execute("UPDATE arb_opportunities SET last=?, seen=seen+1 WHERE id=?", (now, row[0]))
                self.db.commit()
                return None
            c = self.db.execute("INSERT INTO arb_opportunities (ts, kind, event_id, title, legs_json, gross_edge, net_edge, sets, max_size_usd, "
                                "book_depth_ok, lock_days, apr, key, last, seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
                                (now, s["kind"], s["event_id"], s["title"][:200],
                                 json.dumps([{"token": x["token"], "name": x["name"][:120], "price": p} for x, p in zip(s["legs"], r["worst"])]),
                                 round(r["gross"], 5), round(r["net"], 5), r["sets"], r["cost"], int(r["depth_ok"]), round(lock_days, 2),
                                 round(apr, 1), key, now))
            self.db.commit()
            return c.lastrowid

    def _recheck(self, oid, s, q, after, books=None):
        """The same opportunity, at the same size, on the books read again `after` seconds later."""
        try:
            if books is None:
                books = self.books([x["token"] for x in s["legs"]])
            r = priced(s, books, q=q)
            net = r["net"] if r else None
            ok = int(bool(r) and r["net"] >= ARB_MIN_EDGE)
            col = "1s" if after < 2 else "3s"
            with self.lock:
                self.db.execute(f"UPDATE arb_opportunities SET net_{col}=?, survived_{col}=? WHERE id=?", (net, ok, oid))
                self.db.commit()
        except Exception:
            log.exception("arb: a recheck")

    def tick(self, now):
        if now - self._universe_at >= ARB_UNIVERSE_EVERY:
            self.refresh(now)
        self.poll(now)

    def loop(self, stop):
        while not stop.is_set():
            t0 = time.time()
            try:
                self.tick(t0)
                self.status.pop("error", None)
            except Exception as e:
                self.status.update(error=str(e)[:200], error_at=t0)
                log.warning("arb: %s", e)
            stop.wait(max(5, ARB_POLL - (time.time() - t0)))

    # --- what the research route shows ---
    def view(self, now=None):
        now = now or time.time()
        with self.lock:
            rows = self.db.execute("SELECT id, ts, kind, event_id, title, gross_edge, net_edge, sets, max_size_usd, book_depth_ok, lock_days, apr, "
                                   "seen, last, net_1s, net_3s, survived_1s, survived_3s FROM arb_opportunities ORDER BY ts").fetchall()
            polls = self.db.execute("SELECT day, polls, watched, best FROM arb_polls ORDER BY day").fetchall()
        R = [dict(zip(("id", "ts", "kind", "event_id", "title", "gross", "net", "sets", "usd", "depth_ok", "lock_days", "apr", "seen", "last",
                       "net_1s", "net_3s", "s1", "s3"), r)) for r in rows]
        days = {}
        for x in R:
            d = days.setdefault(time.strftime("%Y-%m-%d", time.gmtime(x["ts"])), {"n": 0, "nets": [], "s1": [], "s3": [], "real": 0})
            d["n"] += 1
            d["nets"].append(x["net"])
            if x["s1"] is not None:
                d["s1"].append(x["s1"])
            if x["s3"] is not None:
                d["s3"].append(x["s3"])
            d["real"] += int(self._real(x))
        per_day = [{"day": k, "opportunities": v["n"], "real": v["real"], "avg_net_cents": round(sum(v["nets"]) / len(v["nets"]) * 100, 2),
                    "survived_1s": round(sum(v["s1"]) / len(v["s1"]), 3) if v["s1"] else None,
                    "survived_3s": round(sum(v["s3"]) / len(v["s3"]), 3) if v["s3"] else None} for k, v in sorted(days.items())]
        return {"shadow": ARB_SHADOW, "status": self.status, "per_day": per_day,
                "polls": [{"day": d, "polls": p, "watched": w, "best_cents": None if b is None or b < -8 else round(b * 100, 2)} for d, p, w, b in polls],
                "card": self.card(R, now), "recent": [{k: x[k] for k in ("ts", "kind", "title", "net", "sets", "usd", "depth_ok", "s1", "s3", "seen")}
                                                      for x in R[-15:]][::-1],
                "rules": {"min_edge": ARB_MIN_EDGE, "max_usd": ARB_MAX_USD, "depth_x": ARB_DEPTH_X, "poll": ARB_POLL, "start": CARD_START,
                          "days": CARD_DAYS, "go_count": GO_COUNT, "go_weeks": GO_WEEKS, "go_min_usd": GO_MIN_USD, "go_month": GO_MONTH,
                          "go_apr": GO_APR, "go_top_share": GO_TOP_SHARE}}

    @staticmethod
    def _real(x):
        """An opportunity the card counts: depth for twice the size, $GO_MIN_USD or more, and still there 1 s and 3 s later."""
        return bool(x["depth_ok"] and x["usd"] >= GO_MIN_USD and x["s1"] and x["s3"] and x["net"] >= ARB_MIN_EDGE)

    def card(self, R, now):
        """The card (set 04.12.2026): from CARD_START, at CARD_DAYS. GO needs every check; the best ten then read by a
        person, and real money only with the owner's word. The owner's first look at 48 hours is shown, not judged."""
        xs = [x for x in R if x["ts"] >= CARD_START]
        real = [x for x in xs if self._real(x)]
        span = max(1.0, (now - CARD_START) / 86400)
        profit = lambda x: x["net"] * x["sets"] * min(1.0, ARB_MAX_USD / max(x["usd"], 1e-9))
        month = sum(profit(x) for x in real) / span * 30
        cost = sum(x["usd"] for x in real)
        apr = sum(x["apr"] * x["usd"] for x in real) / cost if cost else None
        by_event = {}
        for x in real:
            by_event[x["event_id"]] = by_event.get(x["event_id"], 0.0) + profit(x)
        top = max(by_event.values()) / sum(by_event.values()) if by_event and sum(by_event.values()) > 0 else None
        weeks = sum(1 for w in range(4) if any(CARD_START + w * 7 * 86400 <= x["ts"] < CARD_START + (w + 1) * 7 * 86400 for x in real))
        look = [x for x in xs if x["ts"] < CARD_START + CARD_LOOK_HOURS * 3600]
        checks = [{"k": "count", "ok": len(real) >= GO_COUNT, "v": len(real)},
                  {"k": "weeks", "ok": weeks >= GO_WEEKS, "v": weeks},
                  {"k": "month", "ok": month >= GO_MONTH, "v": round(month, 2)},
                  {"k": "apr", "ok": apr is not None and apr >= GO_APR, "v": None if apr is None else round(apr, 1)},
                  {"k": "spread", "ok": top is not None and top <= GO_TOP_SHARE, "v": None if top is None else round(top, 2)}]
        days = (now - CARD_START) / 86400
        verdict = "waiting" if days < 0 else "collecting" if days < CARD_DAYS else ("go" if all(c["ok"] for c in checks) else "nogo")
        return {"verdict": verdict, "days": round(max(0.0, days), 2), "need": CARD_DAYS, "checks": checks,
                "look_48h": {"opportunities": len(look), "survived_1s": sum(1 for x in look if x["s1"]),
                             "survived_1s_net": sum(1 for x in look if x["s1"] and (x["net_1s"] or 0) > 0), "real": sum(1 for x in look if self._real(x))},
                "top10": [{k: x[k] for k in ("ts", "kind", "title", "net", "usd", "lock_days", "apr")}
                          for x in sorted(real, key=lambda x: -profit(x))[:10]]}
