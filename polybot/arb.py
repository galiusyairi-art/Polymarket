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

1.534, 💠 Neon (the owner, 10.12.2026: "a new place that tests a new strategy, with real money, how much money is my
choice, a daily chart and a simple card of the trades open now"; "let it run 48 hours in the shadow, and if
readiness.ready is true, move it to live"; "no need for the team, just build it"). The real-money path is here, behind
three gates of its own:
- the mode (arb_state "mode"): "shadow" by default (ARB_SHADOW); "live" by the owner's switch on the tab, or by itself
  48 hours after Neon started once readiness() passes (his words; "auto_live", on by default, off when he switches back
  to the shadow by hand). Readiness, on the last 48 hours of arb_opportunities: >= READY_MIN_OPPS opportunities, >=
  READY_S1 of them still there a second later, a positive mean net edge after the fees;
- his budget (default $0: nothing is bought until he sets one): realised losses plus the cost of every bundle not yet
  settled stay within it, so the budget is the most Neon can lose; ARB_LIVE_MAX_USD an opportunity, ARB_DAILY_CAP of
  buying a UTC day;
- the kill switch: ARB_MAX_UNWINDS bundles in a row with a leg that failed and had to be unwound (leg risk), or a UTC
  day's realised loss of ARB_MAX_DAILY_LOSS, switch it on: no new real order until the owner resets it on the tab;
  a mail says why. Persisted (arb_state): a restart doesn't reset it.
A bundle: the least liquid leg first, each leg a fill-or-kill buy at the price the book showed; a leg refused: the legs
bought are sold back fill-or-kill (unwound), any not sold kept and settled when the market resolves. Complete: a bundle
whose legs are complete Yes + No pairs of one market is merged back into cash at once (live.merge, retried 5 / 15 / 30 s,
then the hourly sweep); the bundles the scanner finds (every No of an event, every Yes with "Other", a deadline pair)
are NOT pairs of one market: Polymarket's SDK has no call that turns them into cash before the resolution (the
negative-risk "convert" isn't in it), so they are held, and the hourly sweep settles and redeems them when the markets
resolve. Every bundle in arb_trades.

1.543, retired (the outside advisor's answer E, 10.12.2026, built on the owner's word): 15,503 polls in 7 days found no
opportunity over 1.5c (the best 0.80c), 19 of 134 negative-risk events pass the safety filters, and without the SDK's
convert the money stays locked to the resolution. ARB_RETIRED: no scan, no poll, no promotion to live, no real order;
only the hourly sweep goes on (anything still held settled and redeemed). The code and its tables stay, as the record.
"""

import datetime as dt
import json
import logging
import math
import re
import threading
import time

log = logging.getLogger("polybot.arb")

ARB_RETIRED = True  # (1.543) see the module's note: the scanner stopped, the sweep kept
ARB_SHADOW = True  # (no order of any kind from here; see the module's note)
ARB_MIN_EDGE = 0.015  # $ a set (or a pair) after the taker fees, at least
ARB_MAX_USD = 25.0  # $ of an opportunity's legs, at most (the size it is judged at)
ARB_DAILY_CAP = 100.0  # $ of bundles bought in a UTC day, at most (real money, 1.534)
ARB_LIVE_MAX_USD = 15.0  # $ of one opportunity's legs in real money (the shadow's cards still judge at ARB_MAX_USD)
ARB_MAX_DAILY_LOSS = 10.0  # $ realised in a UTC day: the kill switch
ARB_MAX_UNWINDS = 2  # bundles in a row unwound (a leg failed): the kill switch
READY_HOURS = 48
READY_MIN_OPPS = 10
READY_S1 = 0.35
MERGE_BACKOFF = (5, 15, 30)  # seconds before each retry of a merge that failed
UNWIND_SLIP = 0.05  # $ a share under what was paid that an unwind's sale may take
SWEEP_EVERY = 3600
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
CREATE TABLE IF NOT EXISTS arb_trades (id INTEGER PRIMARY KEY, ts REAL, kind TEXT, event_id TEXT, title TEXT, opp_id INTEGER,
    legs_json TEXT, sets REAL, cost_usd REAL, fees_usd REAL, merged_usd REAL, proceeds REAL, realized_pnl REAL, status TEXT,
    why TEXT, lock_end REAL, expect REAL, payout REAL, settled REAL, merge_due INTEGER, redeemed REAL);
CREATE TABLE IF NOT EXISTS arb_state (k TEXT PRIMARY KEY, v TEXT);
"""
TRADE_COLS = ("id", "ts", "kind", "event_id", "title", "opp_id", "legs_json", "sets", "cost_usd", "fees_usd", "merged_usd", "proceeds",
              "realized_pnl", "status", "why", "lock_end", "expect", "payout", "settled", "merge_due", "redeemed")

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
        if not complete(e, ms):  # (1.534, the owner's patch: an augmented / placeholder / "Other" event: never a set)
            return out
        if 2 <= len(ms) <= ARB_MAX_LEGS and all(_usable(m) for m in ms):
            legs_no, legs_yes = [], []
            for m in ms:
                t = _tokens(m)
                bid, ask = _num(m.get("bestBid")), _num(m.get("bestAsk"))
                if not t or bid is None or ask is None:
                    legs_no = legs_yes = None
                    break
                name = m.get("groupItemTitle") or m.get("question") or ""
                cid = m.get("conditionId")
                legs_yes.append({"token": t[0], "fee": m.get("feeSchedule"), "least": _least(m), "name": name, "gamma_ask": ask, "cid": cid, "side": "yes"})
                legs_no.append({"token": t[1], "fee": m.get("feeSchedule"), "least": _least(m), "name": name, "gamma_ask": 1 - bid if bid > 0 else 1.0,
                                "cid": cid, "side": "no"})
            if legs_no:
                # (every No: n-1 at least whatever wins, even in an event that can add outcomes; turned into dollars at once)
                out.append({"kind": "no", "event_id": eid, "title": title, "legs": legs_no, "payout": len(legs_no) - 1.0, "lock_end": None})
                # (1.534: a set of every Yes pays $1 only when the outcomes provably cover every result; only an "Other"
                #  leg ever proved it, and the owner's patch refuses every event with one: no Yes sets any more)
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
                                      "gamma_ask": 1 - bid1 if bid1 > 0 else 1.0, "cid": m1.get("conditionId"), "side": "no"},
                                     {"token": k2[0], "fee": m2.get("feeSchedule"), "least": _least(m2), "name": "Yes: " + (m2.get("question") or ""),
                                      "gamma_ask": ask2, "cid": m2.get("conditionId"), "side": "yes"}]})
    return out


# (1.534, the owner's patch, 10.12.2026: "before flagging any negRisk bundle, strictly verify that the event is complete
#  and non-augmented") a name that isn't an outcome's own: a placeholder ("Person C", "Option 2", "TBD", "Unnamed") or a
#  catch-all whose definition can shift ("Other", "Field", "Any other", "None of the above")
PLACEHOLDER = re.compile(r"^\s*(?:other|others|another|any\s+other\b.*|someone\s+else|anyone\s+else|field|the\s+field|rest\s+of\s+field"
                         r"|none|none\s+of\s+the\s+above|no\s+one|nobody|tbd|tba|n/?a|unknown|unnamed|placeholder|\?+|-+"
                         r"|(?:person|candidate|option|outcome|team|player|company|party|choice|nominee|country|club|model)\s*[a-z0-9]{1,2})\s*\.?$", re.I)


def _named(m):
    return str(m.get("groupItemTitle") or "").strip()


def _rule_of(m):
    """A negative-risk market's resolution rule with its own outcome's name taken out: one rule for all of them."""
    if "nr_rule" in m:
        return m["nr_rule"]
    desc, name = (m.get("description") or "").lower(), _named(m).lower()
    if name:  # (whole words only: "A" isn't taken out of "date")
        desc = re.sub(r"(?<!\w)" + re.escape(name) + r"(?!\w)", "<x>", desc)
    return hash(re.sub(r"\s+", " ", desc).strip())


def complete(e, ms):
    """A negative-risk event a bundle may be built on (1.534, the owner's patch): not augmented (no outcome can be added),
    every outcome named explicitly (no placeholder, no "Other"), the names distinct (mutually exclusive), and one
    resolution rule for all of them (their descriptions the same but for the outcome's own name)."""
    if e.get("negRiskAugmented") or len(ms) < 2:
        return False
    names = [_named(m) for m in ms]
    if any(not n or PLACEHOLDER.match(n) or m.get("negRiskOther") for n, m in zip(names, ms)):
        return False
    if len({n.lower() for n in names}) != len(names):
        return False
    return len({_rule_of(m) for m in ms}) == 1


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
        self._swept_at = 0.0
        self.mail = None  # (1.534: the owner's alert mail, (subject, html body); the engine's notifier)
        self.sleep = time.sleep  # (a merge's backoff; the tests put their own)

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
                                                    "orderMinSize", "clobTokenIds", "bestBid", "bestAsk", "feeSchedule", "negRiskOther", "conditionId")}
                        if not e.get("negRisk"):
                            x["rules"], x["created_clause"] = _rules(m)
                        else:  # (1.534: its rule as a fingerprint, its own name taken out: complete())
                            x["nr_rule"] = _rule_of(m)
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
                try:  # (1.534, Neon: real money, only when its mode, its budget and its kill switch allow)
                    self.execute(s, r, books, now, oid)
                except Exception:
                    log.exception("neon: a bundle")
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
        if ARB_RETIRED:
            if now - self._swept_at >= SWEEP_EVERY:
                self._swept_at = now
                self.sweep(now)
            self.status["retired"] = True
            return
        if now - self._universe_at >= ARB_UNIVERSE_EVERY:
            self.refresh(now)
        try:
            self.neon_tick(now)
        except Exception:
            log.exception("neon: the tick")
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
        N = self.neon()
        with self.lock:
            last = self.db.execute("SELECT " + ", ".join(TRADE_COLS) + " FROM arb_trades ORDER BY id DESC LIMIT 20").fetchall()
        return {"retired": ARB_RETIRED, "shadow": N["mode"] != "live", "mode": N["mode"], "kill_switch": N["kill"], "kill_why": N["kill_why"],
                "consecutive_unwinds": N["unwinds"], "daily_realized_pnl": round(self.day_pnl(now), 2), "readiness": self.arb_readiness(now),
                "trades": [self._trade_out(dict(zip(TRADE_COLS, r))) for r in last],
                "status": self.status, "per_day": per_day,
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

    # ================= 💠 Neon: the real-money path (1.534) =================
    def _st(self, k, default=None):
        with self.lock:
            r = self.db.execute("SELECT v FROM arb_state WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else default

    def _put(self, **kv):
        with self.lock:
            for k, v in kv.items():
                self.db.execute("INSERT OR REPLACE INTO arb_state VALUES (?,?)", (k, json.dumps(v)))
            self.db.commit()

    def neon(self):
        """Neon's settings and its risk state, kept in arb_state (a restart keeps them)."""
        return {"mode": self._st("mode", "shadow" if ARB_SHADOW else "live"), "budget": float(self._st("budget", 0.0) or 0.0),
                "auto_live": bool(self._st("auto_live", True)), "kill": bool(self._st("kill", False)), "kill_why": self._st("kill_why"),
                "kill_at": self._st("kill_at"), "unwinds": int(self._st("unwinds", 0) or 0), "started": self._st("started"),
                "promoted": self._st("promoted"), "first_live": self._st("first_live")}

    def _alert(self, subject, body):
        log.warning("NEON %s", subject)
        if self.mail:
            try:
                self.mail(subject, body)
            except Exception as e:
                log.warning("neon: the mail: %s", e)

    # --- the money ---
    def _trades(self, where="", args=()):
        with self.lock:
            rows = self.db.execute("SELECT " + ", ".join(TRADE_COLS) + " FROM arb_trades " + where + " ORDER BY id", args).fetchall()
        return [dict(zip(TRADE_COLS, r)) for r in rows]

    @staticmethod
    def _day(ts):
        return time.strftime("%Y-%m-%d", time.gmtime(ts))

    def realized_total(self):
        return sum(x["realized_pnl"] for x in self._trades("WHERE realized_pnl IS NOT NULL"))

    def open_cost(self):
        return sum((x["cost_usd"] or 0) - (x["proceeds"] or 0) for x in self._trades("WHERE status='held' AND realized_pnl IS NULL"))

    def day_pnl(self, now):
        d = self._day(now)
        return sum(x["realized_pnl"] for x in self._trades("WHERE realized_pnl IS NOT NULL AND settled IS NOT NULL") if self._day(x["settled"]) == d)

    def day_loss(self, now):
        """A UTC day's realised losses (the kill switch's)."""
        d = self._day(now)
        return -sum(min(0.0, x["realized_pnl"]) for x in self._trades("WHERE realized_pnl IS NOT NULL AND settled IS NOT NULL")
                    if self._day(x["settled"]) == d)

    def day_volume(self, now):
        d = self._day(now)
        return sum(x["cost_usd"] or 0 for x in self._trades() if self._day(x["ts"]) == d)

    def budget_used(self):
        return max(0.0, -self.realized_total()) + self.open_cost()

    def live_ok(self, now):
        """(may it buy now, the dollars it may put in one bundle, or why not). The mode is read first: in the shadow the
        trader is never touched."""
        N = self.neon()
        if N["mode"] != "live":
            return False, 0.0, "shadow"
        if N["kill"]:
            return False, 0.0, "kill switch: " + str(N["kill_why"] or "")
        t = self.T.trader
        if not (t and t.configured()):
            return False, 0.0, "the wallet isn't connected"
        try:
            if t.stopped():
                return False, 0.0, "real money is stopped"
        except Exception:
            pass
        left = min(ARB_LIVE_MAX_USD, N["budget"] - self.budget_used(), ARB_DAILY_CAP - self.day_volume(now))
        if left < 1.0:
            return False, 0.0, "no budget left" if N["budget"] - self.budget_used() < 1.0 else "the day's cap"
        return True, left, None

    # --- a bundle ---
    def execute(self, s, r, books, now, opp_id=None):
        """An opportunity in real money, when live_ok: the size within the dollars allowed, every leg fill-or-kill at the
        price its book showed, the least liquid first; complete: merged (pairs of one market) or held; a leg refused:
        unwound. The row in arb_trades; the kill switch checked. None when nothing was sent."""
        ok, left, why = self.live_ok(now)
        if not ok:
            self.status["neon_skip"] = why
            return None
        per = r["cost"] / max(r["sets"], 1e-9)
        q = math.floor(left / per)
        r2 = priced(s, books, q=q) if q > 0 else None
        if not r2 or r2["net"] < ARB_MIN_EDGE or not r2["depth_ok"] or r2["cost"] > left + 1e-9:
            self.status["neon_skip"] = "too small / not deep enough at the live size"
            return None
        asks = [books[x["token"]] for x in s["legs"]]
        walks = [_walk(a, q) for a in asks]
        if any(w is None for w in walks):
            return None
        t = self.T.trader
        have = t.balance()
        if have is not None and have < r2["cost"]:
            self.status["neon_skip"] = f"cash ${have:.2f} < ${r2['cost']:.2f}"
            return None
        depth = [sum(sz for p, sz in a if p <= w[1] + 1e-9) for a, w in zip(asks, walks)]
        done, failed = [], None
        for i in sorted(range(len(s["legs"])), key=lambda i: depth[i]):  # (the least liquid leg first)
            x, w = s["legs"][i], walks[i]
            dollars = math.ceil(w[0] * 100 - 1e-6) / 100
            sh, paid, oid, err = t.buy_token(x["token"], dollars, w[1], "FOK")
            if sh <= 0:
                failed = (x, err or "nothing filled")
                break
            done.append({"token": x["token"], "cid": x.get("cid"), "side": x.get("side"), "name": x["name"][:120], "shares": round(sh, 4),
                         "paid": round(paid, 4), "price": round(paid / sh, 4), "order": oid,
                         "fee": round(fee(x["fee"], w[1]) * sh, 4)})
        cost = round(sum(d["paid"] for d in done), 4)
        fees = round(sum(d["fee"] for d in done), 4)
        base = {"ts": now, "kind": s["kind"], "event_id": s["event_id"], "title": s["title"][:200], "opp_id": opp_id, "sets": q,
                "cost_usd": cost, "fees_usd": fees, "lock_end": s.get("lock_end")}
        if failed and not done:  # (the first leg refused: nothing bought, nothing at risk)
            tid = self._insert(dict(base, legs_json=json.dumps([]), status="failed", why=f"{failed[0]['name'][:80]}: {failed[1]}"[:300]))
            return tid
        if failed:
            return self._unwind(base, done, failed, now)
        self._put(unwinds=0)
        n = min(d["shares"] for d in done)
        pairs = self._pairs(done)
        if pairs:
            tid = self._insert(dict(base, legs_json=json.dumps(done), status="held", expect=round(n * s["payout"], 4),
                                    why="ממזג לכסף", merge_due=1))
            self._merge(tid, pairs, n, now, retry=True)
        else:
            tid = self._insert(dict(base, legs_json=json.dumps(done), status="held", expect=round(n * s["payout"], 4),
                                    why="מוחזק עד ההכרעה (אין מיזוג לסט כזה)"))
        self._trip(now)
        return tid

    def _insert(self, row):
        cols = [c for c in TRADE_COLS if c != "id" and c in row]
        with self.lock:
            c = self.db.execute(f"INSERT INTO arb_trades ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", [row[k] for k in cols])
            self.db.commit()
            return c.lastrowid

    def _update(self, tid, **kv):
        with self.lock:
            self.db.execute(f"UPDATE arb_trades SET {', '.join(k + '=?' for k in kv)} WHERE id=?", [*kv.values(), tid])
            self.db.commit()

    @staticmethod
    def _pairs(legs):
        """The markets whose Yes and No are both in the bundle (a complete set of one market: merged into $1 a pair);
        [] unless every leg is in such a pair."""
        by = {}
        for d in legs:
            by.setdefault(d.get("cid"), set()).add(d.get("side"))
        if None in by or any(v != {"yes", "no"} for v in by.values()):
            return []
        return sorted(by)

    def _merge(self, tid, cids, n, now, retry=True):
        """The pairs back into cash: each market's n pairs merged (Polymarket's relayer), retried after MERGE_BACKOFF;
        still failing: held, merge_due for the hourly sweep, and a mail."""
        t = self.T.trader
        waits = (0,) + (MERGE_BACKOFF if retry else ())
        err = None
        for w in waits:
            if w:
                self.sleep(w)
            try:
                for cid in cids:
                    t.merge(cid, amount=n)
                err = None
                break
            except Exception as e:
                err = f"{type(e).__name__}: {e}"[:200]
        x = self._trades("WHERE id=?", (tid,))[0]
        if err is None:
            got = round(n * len(cids), 4)  # ($1 a merged Yes + No pair, n pairs in each market)
            self._update(tid, status="merged", merged_usd=got, realized_pnl=round(got + (x["proceeds"] or 0) - x["cost_usd"], 4),
                         settled=now, merge_due=0, why=None)
            return True
        self._update(tid, why=f"המיזוג נכשל: {err} · ינסה שוב בסריקה השעתית", merge_due=1)
        if retry:
            self._alert("💠 Neon: מיזוג נכשל", f"<p>הסט <b>{x['title']}</b> נקנה במלואו (${x['cost_usd']:.2f}) אבל המיזוג לכסף נכשל אחרי "
                                              f"{len(MERGE_BACKOFF)} ניסיונות חוזרים: {err}.</p><p>המניות נשמרות, והסריקה השעתית תנסה שוב.</p>")
        return False

    def _unwind(self, base, done, failed, now):
        """A leg refused after others filled (leg risk): each leg bought sold back fill-or-kill, at most UNWIND_SLIP under
        what it cost; a leg that can't be sold is held to the resolution. Counted: ARB_MAX_UNWINDS in a row trip the switch."""
        t = self.T.trader
        got, left = 0.0, []
        for d in done:
            st, money, sold, err = t.sell(d["token"], d["shares"], max(0.01, round(d["price"] - UNWIND_SLIP, 2)))
            if st == "filled" and sold > 0:
                d["sold"], d["got"] = round(sold, 4), round(money, 4)
                got += money
            else:
                d["unwind_error"] = (err or "לא נמכר")[:160]
                left.append(d)
        cost = base["cost_usd"]
        why = f"רגל נכשלה ({failed[0]['name'][:60]}: {failed[1]})"
        if left:
            tid = self._insert(dict(base, legs_json=json.dumps(done), status="held", proceeds=round(got, 4),
                                    why=why + f" · {len(left)} רגליים לא נמכרו: מוחזקות עד ההכרעה"))
        else:
            tid = self._insert(dict(base, legs_json=json.dumps(done), status="unwound", proceeds=round(got, 4),
                                    realized_pnl=round(got - cost, 4), settled=now, why=why))
        n = self.neon()["unwinds"] + 1
        self._put(unwinds=n)
        self._trip(now, detail=f"<p>הבאנדל האחרון: <b>{base['title']}</b>. {why}. נקנו {len(done)} רגליים ב-${cost:.2f}, "
                               f"נמכרו בחזרה ב-${got:.2f}{f', {len(left)} לא נמכרו' if left else ''}.</p>")
        return tid

    def _trip(self, now, detail=""):
        """The kill switch: ARB_MAX_UNWINDS unwinds in a row, or the day's realised loss at ARB_MAX_DAILY_LOSS."""
        N = self.neon()
        if N["kill"]:
            return False
        loss = self.day_loss(now)
        why = (f"{N['unwinds']} באנדלים ברצף שרגל שלהם נכשלה ובוטלה" if N["unwinds"] >= ARB_MAX_UNWINDS
               else f"הפסד שמומש היום ${loss:.2f} (התקרה ${ARB_MAX_DAILY_LOSS:.0f})" if loss >= ARB_MAX_DAILY_LOSS - 1e-9 else None)
        if not why:
            return False
        self._put(kill=True, kill_why=why, kill_at=now)
        self._alert("🛑 Neon נעצר: מתג ההשבתה הופעל", f"<p><b>{why}</b>.</p>{detail}<p>הרווח/הפסד שמומש היום: ${self.day_pnl(now):+.2f}.</p>"
                                                    "<p>אין יותר הוראות בכסף אמיתי עד שתאפס את המתג בטאב 💠 Neon. הסריקה בצל ממשיכה.</p>")
        return True

    # --- the gate, the promotion, the sweep ---
    def arb_readiness(self, now=None):
        """The owner's gate (10.12.2026), on the last READY_HOURS of opportunities: at least READY_MIN_OPPS, at least
        READY_S1 still there a second later, and a positive mean net edge after the fees."""
        now = now or time.time()
        with self.lock:
            rows = self.db.execute("SELECT net_edge, survived_1s FROM arb_opportunities WHERE ts >= ?", (now - READY_HOURS * 3600,)).fetchall()
        n = len(rows)
        s1 = [x[1] for x in rows if x[1] is not None]
        rate = sum(s1) / len(s1) if s1 else None
        avg = sum(x[0] for x in rows) / n if n else None
        ready = n >= READY_MIN_OPPS and rate is not None and rate >= READY_S1 and avg is not None and avg > 0
        return {"ready": bool(ready), "opps_48h": n, "survived_1s_pct": None if rate is None else round(rate * 100, 1),
                "avg_net_edge": None if avg is None else round(avg, 4),
                "rules": {"hours": READY_HOURS, "min_opps": READY_MIN_OPPS, "survived_1s_pct": READY_S1 * 100, "avg_net_edge": 0}}

    def neon_tick(self, now):
        """Every poll: Neon's start kept; promoted to live by itself READY_HOURS after it started once the gate passes (the
        owner's words), unless he switched it back by hand; the hourly sweep."""
        N = self.neon()
        if N["started"] is None:
            self._put(started=now)
            return
        if (N["mode"] == "shadow" and N["auto_live"] and not N["kill"] and now - N["started"] >= READY_HOURS * 3600
                and self.arb_readiness(now)["ready"]):
            self._put(mode="live", promoted=now, first_live=N["first_live"] or now)
            R = self.arb_readiness(now)
            self._alert("💠 Neon עבר לכסף אמיתי", f"<p>המוכנות עברה: {R['opps_48h']} הזדמנויות ב-48 שעות, {R['survived_1s_pct']}% שרדו שנייה, "
                                                 f"רווח נקי ממוצע {R['avg_net_edge'] * 100:.2f}¢ לסט.</p><p>מעכשיו: עד ${ARB_LIVE_MAX_USD:.0f} להזדמנות, "
                                                 f"עד ${ARB_DAILY_CAP:.0f} ביום, בתוך התקציב שלך (${N['budget']:.0f})."
                                                 f"{'' if N['budget'] >= 1 else ' <b>התקציב עדיין $0: שום דבר לא ייקנה עד שתקבע תקציב בטאב.</b>'}</p>")
        if now - self._swept_at >= SWEEP_EVERY:
            self._swept_at = now
            self.sweep(now)
        self._trip(now)

    def sweep(self, now):
        """The held bundles: a merge that failed tried again; a bundle whose markets have all resolved settled at their
        final prices and redeemed (gasless, the relayer), its realised profit counted."""
        held = self._trades("WHERE status='held'") + self._trades("WHERE status='resolved' AND redeemed IS NULL")
        if not held:
            return 0
        t = self.T.trader
        if not (t and t.configured()):
            return 0
        n = 0
        for x in held:
            legs = json.loads(x["legs_json"] or "[]")
            if x["status"] == "held" and x["merge_due"]:
                pairs = self._pairs(legs)
                if pairs and self._merge(x["id"], pairs, min(d["shares"] for d in legs), now, retry=False):
                    n += 1
                continue
            cids = sorted({d.get("cid") for d in legs if d.get("cid")})
            final = self._final(cids)
            if final is None:
                continue
            if x["status"] == "held":
                pay = sum((d["shares"] - (d.get("sold") or 0)) * final.get(d["token"], 0.0) for d in legs)
                self._update(x["id"], status="resolved", payout=round(pay, 4), settled=now,
                             realized_pnl=round(pay + (x["proceeds"] or 0) - x["cost_usd"], 4))
                n += 1
            err = None
            for cid in cids:
                try:
                    t.redeem(cid)
                except Exception as e:
                    err = f"{type(e).__name__}: {e}"[:200]
            self._update(x["id"], redeemed=None if err else now, why=f"הפדיון נכשל: {err}" if err else x["why"])
        return n

    def _final(self, cids):
        """{token: its final price} when every one of the markets has resolved, else None (Gamma's markets)."""
        if not cids:
            return None
        from .papertests import GAMMA
        d = self.T.get(f"{GAMMA}/markets?condition_ids={','.join(cids)}&limit={len(cids)}")
        ms = d if isinstance(d, list) else (d or {}).get("markets") or []
        out, seen = {}, set()
        for m in ms:
            try:
                toks, px = json.loads(m.get("clobTokenIds") or "[]"), [float(p) for p in json.loads(m.get("outcomePrices") or "[]")]
            except (TypeError, ValueError):
                return None
            if not m.get("closed") or len(toks) != 2 or len(px) != 2 or max(px) < 0.99:
                return None
            out.update({str(toks[0]): px[0], str(toks[1]): px[1]})
            seen.add(m.get("conditionId"))
        return out if seen >= set(cids) else None

    # --- the owner's controls, the tab ---
    def neon_set(self, budget=None, auto_live=None, mode=None, reset=False, now=None):
        now = now or time.time()
        N = self.neon()
        if budget is not None:
            self._put(budget=max(0.0, min(1000.0, float(budget))))
        if auto_live is not None:
            self._put(auto_live=bool(auto_live))
        if reset:
            self._put(kill=False, kill_why=None, kill_at=None, unwinds=0)
        if mode == "shadow" and N["mode"] != "shadow":
            self._put(mode="shadow", auto_live=False)  # (back by hand: no promotion by itself after it)
        elif mode == "live" and N["mode"] != "live":
            if ARB_RETIRED:
                return {"error": "אסטרטגיה 1 הוצאה משימוש (1.543, לפי היועץ): אין מעבר לכסף אמיתי"}
            t = self.T.trader
            if not (t and t.configured()):
                return {"error": "הארנק של פולימרקט לא מחובר"}
            if not self.arb_readiness(now)["ready"]:
                return {"error": "המוכנות עוד לא עברה: אין מעבר לכסף אמיתי לפני שהשער עובר"}
            self._put(mode="live", promoted=now, first_live=N["first_live"] or now)
        return {"ok": True, "neon": self.view_neon(now)}

    @staticmethod
    def _trade_out(x):
        legs = json.loads(x.get("legs_json") or "[]")
        out = {k: x[k] for k in TRADE_COLS if k != "legs_json"}
        out["legs"] = [{k: d.get(k) for k in ("name", "side", "shares", "price", "paid", "sold", "got", "unwind_error")} for d in legs]
        return out

    def view_neon(self, now=None):
        now = now or time.time()
        N = self.neon()
        T = self._trades()
        real = [x for x in T if x["realized_pnl"] is not None and x["settled"]]
        daily = {}
        for x in real:
            d = daily.setdefault(self._day(x["settled"]), {"real": 0.0, "n_real": 0})
            d["real"] += x["realized_pnl"]
            d["n_real"] += 1
        held = [x for x in T if x["status"] == "held" and x["realized_pnl"] is None]
        R = self.arb_readiness(now)
        start = N["started"] or now
        with self.lock:
            opps = self.db.execute("SELECT net_edge, sets, max_size_usd, survived_1s FROM arb_opportunities WHERE ts >= ?", (start,)).fetchall()
        paper = sum(net * min(sets, ARB_LIVE_MAX_USD / max(usd / max(sets, 1e-9), 1e-9)) for net, sets, usd, s1 in opps if s1 and sets and usd)
        t = self.T.trader
        cash = None
        try:
            cash = t.balance() if t and t.configured() else None
        except Exception:
            cash = None
        ok, left, why = self.live_ok(now)
        used = self.budget_used()
        return {"now": now, "retired": ARB_RETIRED, "settings": N, "wallet": cash is not None, "cash": cash, "can_buy": ok, "can_buy_why": why,
                "readiness": R, "hours": round((now - start) / 3600, 1), "need_hours": READY_HOURS,
                "summary": {"realized": round(sum(x["realized_pnl"] for x in real), 2), "today": round(self.day_pnl(now), 2),
                            "day_loss": round(self.day_loss(now), 2), "day_volume": round(self.day_volume(now), 2),
                            "open_n": len(held), "open_cost": round(self.open_cost(), 2), "budget_used": round(used, 2),
                            "budget_left": round(max(0.0, N["budget"] - used), 2), "trades": len(T),
                            "merged": sum(1 for x in T if x["status"] == "merged"), "unwound": sum(1 for x in T if x["status"] == "unwound"),
                            "opps": len(opps), "opps_s1": sum(1 for o in opps if o[3]), "paper": round(paper, 2)},
                "daily": [{"k": k, "real": round(v["real"], 2), "n_real": v["n_real"]} for k, v in sorted(daily.items())][-45:],
                "open": [self._trade_out(x) for x in held][::-1], "recent": [self._trade_out(x) for x in T[-20:]][::-1],
                "scan": {k: self.status.get(k) for k in ("polled", "found", "watch", "universe", "error", "neon_skip")},
                "rules": {"max_usd": ARB_LIVE_MAX_USD, "daily_cap": ARB_DAILY_CAP, "max_daily_loss": ARB_MAX_DAILY_LOSS,
                          "max_unwinds": ARB_MAX_UNWINDS, "min_edge": ARB_MIN_EDGE}}
