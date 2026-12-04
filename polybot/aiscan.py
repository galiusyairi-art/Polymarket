"""AI launches from their own sources, in the shadow (the owner, 04.12.2026, with an outside advisor's plan: "a free
primary-source AI/tech scanner: alert me, and measure whether we see a launch before Polymarket reprices").

A chaos review of the plan on real data changed it before a line was written:
- the SDK releases (GitHub, PyPI) came 37 minutes to 6.5 hours AFTER the price's jump on every launch checked (Opus 09-22,
  Haiku 5.5 10-07, Fable 5.2 11-09, Astra 6.1 11-17, ...); PyPI's own cache holds a page 15 minutes. Kept as a lagging
  record only: never a signal, never a mail;
- "entity + keyword" matched 231 events and 2,115 markets: every SDK patch (about 12 a week) would have mailed dozens of
  "high" matches. A signal here is a model the labs' own pages name for the first time, of a family and version a
  release market asks about ("Next Claude Opus (5.6+)", "GPT-7", "Gemini Helix");
- an announcement isn't a release (a model announced 09-30 for partners was released 10-13): only an item that says it is
  available (available, rolling out, in the API, now live) is "high"; the rest is "announcement", recorded, not mailed;
- the first leg of a launch's jump takes 1-2 minutes (the markets hear it from X first), so t0 is likely after it: each
  signal also records the price 30, 10 and 5 minutes before it was seen, and the minute the price first rose 5c.

AISCAN_SHADOW is a constant of the code: nothing here trades. Real money from this needs the card's verdict (set
04.12.2026, before its data) and the owner's word.
"""

import hashlib
import html
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

log = logging.getLogger("polybot.aiscan")

AISCAN_SHADOW = True
AISCAN_MIN_CONF = "high"  # mailed: "high" only ("announcement" is recorded, not mailed)
POLL = 30
LAG_EVERY = 600
MARKETS_EVERY = 1800
SNAPS = (60, 300, 900, 3600)
BEFORE = (1800, 600, 300)
COOLDOWN = 6 * 3600  # one mail per launch (model) in this
MAIL_BELOW = 0.90  # mailed only if some matched market's Yes was under this when it was seen
JUMP = 0.05
UA = {"User-Agent": "Mozilla/5.0 (compatible; research-reader/1.0)"}
CARD_START = 1796428800.0  # 05.12.2026 00:00 UTC
CARD_MIN_EVENTS = 8
CARD_MIN_WEEKS = 12
GO_SHARE = 0.5  # of launches seen no later than the jump, or the ask at +60 s at or under GO_ASK60 on launches that resolved Yes
GO_ASK60 = 0.85
GO_EDGE = 0.05
KILL_LATE = 120  # s: the median sighting this much after the jump ...
KILL_ASK60 = 0.93  # ... and the ask at +60 s at or over this on KILL_SHARE of launches: dropped
KILL_SHARE = 0.70

# (name, url, kind, link prefix for "html"): the labs' own pages ("primary") and the lagging record ("lag")
SOURCES = (
    ("openai", "https://openai.com/news/rss.xml", "rss", None),
    ("deepmind", "https://deepmind.google/blog/rss.xml", "rss", None),
    ("google-ai", "https://blog.google/technology/ai/rss/", "rss", None),
    ("anthropic", "https://www.anthropic.com/news", "html", "/news/"),
    ("xai", "https://x.ai/news", "html", "/news/"),
    ("meta-ai", "https://ai.meta.com/blog/", "html", "/blog/"),
    ("gh:openai-python", "https://github.com/openai/openai-python/releases.atom", "lag", None),
    ("gh:anthropic-sdk-python", "https://github.com/anthropics/anthropic-sdk-python/releases.atom", "lag", None),
    ("gh:python-genai", "https://github.com/googleapis/python-genai/releases.atom", "lag", None),
    ("gh:transformers", "https://github.com/huggingface/transformers/releases.atom", "lag", None),
    ("gh:vllm", "https://github.com/vllm-project/vllm/releases.atom", "lag", None),
    ("pypi:openai", "https://pypi.org/pypi/openai/json", "pypi", None),
    ("pypi:anthropic", "https://pypi.org/pypi/anthropic/json", "pypi", None),
    ("pypi:google-genai", "https://pypi.org/pypi/google-genai/json", "pypi", None),
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS aiscan_events (id INTEGER PRIMARY KEY, source TEXT, uid TEXT, entity TEXT, title TEXT, url TEXT,
    published_ts REAL, detected_ts REAL, raw_snippet TEXT, UNIQUE (source, uid));
CREATE TABLE IF NOT EXISTS aiscan_sources (source TEXT PRIMARY KEY, seeded INTEGER, etag TEXT, modified TEXT, hash TEXT);
CREATE TABLE IF NOT EXISTS aiscan_models (model TEXT PRIMARY KEY, ts REAL, event_id INTEGER);
CREATE TABLE IF NOT EXISTS aiscan_signals (id INTEGER PRIMARY KEY, event_id INTEGER, model TEXT, conf TEXT, market TEXT,
    question TEXT, slug TEXT, token TEXT, ts REAL, best_bid REAL, best_ask REAL, mid REAL, spread REAL, ask_1m REAL,
    mid_1m REAL, mid_5m REAL, mid_15m REAL, mid_60m REAL, max_move REAL, p_30m REAL, p_10m REAL, p_5m REAL,
    t_jump REAL, mailed INTEGER, outcome REAL);
CREATE INDEX IF NOT EXISTS aiscan_signals_ts ON aiscan_signals (ts);
"""

_AVAIL = re.compile(r"\bavailable\b|rolling out|\bin the api\b|\bvia the api\b|\bapi\b|now live|generally available|starting today|"
                    r"\btoday\b.*\b(?:launch|releas|ship)", re.I)
_DROP = {"next", "new", "the", "model", "models", "will", "be", "a", "an", "s"}
_COMPANY = {"google", "openai", "anthropic", "meta", "xai", "microsoft", "alibaba", "ai"}
_VER = r"(\d+(?:\.\d+)?)"


def target_of(title):
    """A release market's model, from its event's title: {"name", "words", "min"} or None. "Next Claude Opus (5.6+)
    released by...?" -> claude opus, 5.6 or later; "GPT-7 released by...?" -> gpt, 7 or later; "Gemini Helix released
    by...?" -> gemini helix, any."""
    t = (title or "").strip()
    if not re.search(r"\breleased\b|made available", t, re.I):  # ("will X release a social network": not a model)
        return None
    m = re.search(r"\(?(\d+(?:\.\d+)?)\+\)?", t)
    low = float(m.group(1)) if m else None
    if m:
        t = t[:m.start()] + t[m.end():]
    name = re.split(r"\s*\(|\s+(?:be\s+)?(?:released|made available)\b", t, maxsplit=1, flags=re.I)[0]
    name = re.sub(r"^(?:when will|will|which)\s+", "", name, flags=re.I)
    name = re.sub(r"^(?:the\s+)?(?:next|new)\s+", "", name, flags=re.I).strip()
    if low is None:
        v = re.match(rf"^(.*?)[\s\-]+{_VER}$", name)
        if v:
            name, low = v.group(1), float(v.group(2))
    words = [w for w in re.split(r"[^a-z0-9]+", name.lower()) if len(w) > 1 and w not in _DROP]
    if len(words) > 1:
        words = [w for w in words if w not in _COMPANY] or words
    if not words or len(words) > 4 or all(w in _COMPANY for w in words):
        return None
    return {"name": " ".join(words), "words": words, "min": low}


def _vkey(v):
    return tuple(int(x) for x in str(v).split("."))


def model_in(text, tg):
    """The model of a target an item's text names (with its version when the target asks for one), or None."""
    s = (text or "").lower()
    if not all(re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z])", s) for w in tg["words"]):
        return None
    found = []
    for w in tg["words"]:
        found += re.findall(rf"(?<![a-z0-9]){re.escape(w)}[\s\-]*(?:model\s*)?v?{_VER}(?![\d.]*\d)", s)
        found += re.findall(rf"(?<![\d.]){_VER}[\s\-]+{re.escape(w)}(?![a-z])", s)
    if tg["min"] is None:  # (a codename: the model with the version it is named with, if any)
        return f"{tg['name']} {max(found, key=_vkey)}" if found else tg["name"]
    ok = [v for v in found if _vkey(v) >= _vkey(_fmt(tg["min"]))]
    return f"{tg['name']} {max(ok, key=_vkey)}" if ok else None


def _fmt(x):
    return ("%g" % x) if x is not None else ""


def _text(x):
    return html.unescape(re.sub(r"<[^>]+>", " ", x or "")).strip()


def parse_feed(body):
    """RSS or Atom: [{uid, title, url, published, snippet}]."""
    out = []
    root = ET.fromstring(body)
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag not in ("item", "entry"):
            continue
        f = {c.tag.rsplit("}", 1)[-1]: c for c in el}
        link = f.get("link")
        url = (link.get("href") or link.text or "").strip() if link is not None else ""
        title = _text((f.get("title").text if f.get("title") is not None else "") or "")
        pub = None
        for k in ("pubDate", "published", "updated"):
            if f.get(k) is not None and f[k].text:
                try:
                    pub = parsedate_to_datetime(f[k].text).timestamp()
                except (TypeError, ValueError):
                    try:
                        import datetime as dt
                        pub = dt.datetime.fromisoformat(f[k].text.strip().replace("Z", "+00:00")).timestamp()
                    except ValueError:
                        pub = None
                break
        snip = ""
        for k in ("description", "summary", "content"):
            if f.get(k) is not None:
                snip = _text(f[k].text or "")[:600]
                break
        uid = ((f.get("guid").text if f.get("guid") is not None else None) or (f.get("id").text if f.get("id") is not None else None) or url or title)
        out.append({"uid": str(uid).strip(), "title": title, "url": url, "published": pub, "snippet": snip})
    return out


def parse_links(body, base, prefix):
    """A page of posts: each link under prefix with its text, [{uid, title, url, published, snippet}]."""
    out, seen = [], set()
    host = re.match(r"^(https?://[^/]+)", base).group(1)
    for href, inner in re.findall(r'<a[^>]+href="([^"#?]+)"[^>]*>(.*?)</a>', body, re.S | re.I):
        path = href[len(host):] if href.startswith(host) else href
        if not path.startswith(prefix) or path.rstrip("/") == prefix.rstrip("/") or path in seen:
            continue
        title = re.sub(r"\s+", " ", _text(inner))
        if len(title) < 4:
            continue
        seen.add(path)
        out.append({"uid": path, "title": title[:300], "url": host + path, "published": None, "snippet": ""})
    return out


def parse_pypi(body):
    d = json.loads(body)
    out = []
    for v, files in (d.get("releases") or {}).items():
        ts = None
        for f in files or []:
            try:
                import datetime as dt
                ts = dt.datetime.fromisoformat(f["upload_time_iso_8601"].replace("Z", "+00:00")).timestamp()
                break
            except (KeyError, ValueError):
                continue
        out.append({"uid": v, "title": f"{d.get('info', {}).get('name')} {v}", "url": f"https://pypi.org/project/{d.get('info', {}).get('name')}/{v}/",
                    "published": ts, "snippet": ""})
    return out


def fetch(url, etag=None, modified=None, timeout=15):
    """(status, body or None, etag, modified): a conditional GET; 304 is "nothing new"."""
    h = dict(UA)
    if etag:
        h["If-None-Match"] = etag
    if modified:
        h["If-Modified-Since"] = modified
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace"), r.headers.get("ETag"), r.headers.get("Last-Modified")
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return 304, None, etag, modified
        raise


class AIScan:
    def __init__(self, tests, mail=None, fetcher=fetch, books=None, history=None):
        self.T = tests
        self.db, self.lock = tests.db, tests.lock
        with self.lock:
            self.db.executescript(SCHEMA)
            self.db.commit()
        self.mail = mail  # (subject, html): the notifier's, or None
        self.fetcher = fetcher
        self._books = books
        self._history = history
        self.health = {}
        self.targets = []  # [{"name", "words", "min", "event", "slug", "markets": [{"id", "q", "token"}]}]
        self._markets_at = 0.0
        self._lag_at = 0.0
        self._mailed = {}

    # --- the release markets: Gamma's AI events, every MARKETS_EVERY ---
    def refresh_markets(self, now, events=None):
        if events is None:
            from .papertests import GAMMA
            events = []
            for off in range(0, 1000, 100):
                page = self.T.get(f"{GAMMA}/events?tag_slug=ai&active=true&closed=false&limit=100&offset={off}") or []
                events += page
                if len(page) < 100:
                    break
        out = []
        for e in events:
            tg = target_of(e.get("title"))
            if not tg:
                continue
            ms = []
            for m in e.get("markets") or []:
                if m.get("closed"):
                    continue
                try:
                    yes = json.loads(m["clobTokenIds"])[0]
                except (KeyError, TypeError, ValueError):
                    continue
                ms.append({"id": str(m.get("conditionId") or m.get("id")), "q": m.get("question") or "", "token": str(yes)})
            if ms:
                out.append(dict(tg, event=e.get("title"), slug=e.get("slug"), markets=ms))
        self.targets = out
        self._markets_at = now
        return len(out)

    # --- the sources ---
    def poll(self, now, lag=None):
        if lag is None:
            lag = now - self._lag_at >= LAG_EVERY
            if lag:
                self._lag_at = now
        new = []
        for name, url, kind, prefix in SOURCES:
            if (kind in ("lag", "pypi")) != bool(lag):
                continue
            h = self.health.setdefault(name, {"errors": 0, "items": 0})
            with self.lock:
                row = self.db.execute("SELECT seeded, etag, modified, hash FROM aiscan_sources WHERE source=?", (name,)).fetchone()
            seeded, etag, modified, digest = row or (0, None, None, None)
            try:
                status, body, etag2, modified2 = self.fetcher(url, etag, modified)
                h.update(last=now, status=status)
                if body is None:
                    continue
                d2 = hashlib.sha1(body.encode()).hexdigest()
                if d2 == digest:
                    continue
                items = (parse_feed(body) if kind in ("rss", "lag") else parse_links(body, url, prefix) if kind == "html" else parse_pypi(body))
            except Exception as e:
                h["errors"] += 1
                h.update(last=now, error=str(e)[:160], error_at=now)
                continue
            got = []
            with self.lock:
                for it in items:
                    c = self.db.execute("INSERT OR IGNORE INTO aiscan_events (source, uid, entity, title, url, published_ts, detected_ts, raw_snippet) "
                                        "VALUES (?,?,?,?,?,?,?,?)", (name, it["uid"], name.split(":")[0], it["title"], it["url"], it["published"],
                                                                     now, it["snippet"]))
                    if c.rowcount:
                        got.append(dict(it, id=c.lastrowid, source=name, kind=kind))
                self.db.execute("INSERT OR REPLACE INTO aiscan_sources VALUES (?,?,?,?,?)", (name, 1, etag2, modified2, d2))
                self.db.commit()
            h["items"] = h.get("items", 0) + len(got)
            if not seeded:
                for it in got:  # (the first look: what is there already, and the models it names, are the baseline)
                    self._models(it, now, record=True)
                continue
            if kind in ("rss", "html"):
                new += got
        out = []
        for it in new:
            out += self.on_item(it, now)
        return out

    def _models(self, it, now, record=False):
        text = f"{it['title']} {it.get('snippet') or ''}"
        found = []
        for tg in self.targets:
            mdl = model_in(text, tg)
            if not mdl:
                continue
            with self.lock:
                c = self.db.execute("INSERT OR IGNORE INTO aiscan_models VALUES (?,?,?)", (mdl, now, it.get("id")))
                self.db.commit()
            if c.rowcount and not record:
                found.append((mdl, tg))
        return found

    def on_item(self, it, now):
        """A new item of a lab's own page: each model it names for the first time, of a release market's family and
        version, is a signal on every open market of that event."""
        sigs = []
        conf = "high" if _AVAIL.search(f"{it['title']} {it.get('snippet') or ''}") else "announcement"
        for mdl, tg in self._models(it, now):
            rows = []
            for m in tg["markets"]:
                bid, ask = self.best(m["token"])
                mid = (bid + ask) / 2 if bid is not None and ask is not None else None
                before = self.before(m["token"], now)
                with self.lock:
                    c = self.db.execute("INSERT INTO aiscan_signals (event_id, model, conf, market, question, slug, token, ts, best_bid, best_ask, mid, "
                                        "spread, p_30m, p_10m, p_5m, mailed) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                                        (it["id"], mdl, conf, m["id"], m["q"], tg.get("slug"), m["token"], now, bid, ask, mid,
                                         None if mid is None else ask - bid, *before))
                    self.db.commit()
                rows.append({"id": c.lastrowid, "q": m["q"], "bid": bid, "ask": ask, "mid": mid, "token": m["token"]})
                for after in SNAPS:
                    t = threading.Timer(after, self.snap, args=(c.lastrowid, m["token"], after, now))
                    t.daemon = True
                    t.start()
            sigs.append({"model": mdl, "conf": conf, "rows": rows})
            self.alert(it, mdl, tg, conf, rows, now)
        return sigs

    def alert(self, it, mdl, tg, conf, rows, now):
        if conf != "high" and AISCAN_MIN_CONF == "high":
            return False
        if (mdl in self._mailed and now - self._mailed[mdl] < COOLDOWN) or not self.mail:
            return False
        if not any(r["mid"] is not None and r["mid"] < MAIL_BELOW for r in rows):
            return False  # (priced in already)
        self._mailed[mdl] = now
        lines = "".join(f"<tr><td style='padding:4px 8px'>{html.escape(r['q'])}</td><td dir='ltr'>{_c(r['bid'])} / {_c(r['ask'])}</td></tr>"
                        for r in rows)
        body = (f"<p><b>{html.escape(it['source'])}</b>: <a href='{html.escape(it['url'])}'>{html.escape(it['title'])}</a></p>"
                f"<p>{html.escape((it.get('snippet') or '')[:300])}</p><p>נראה ב-{time.strftime('%H:%M:%S UTC', time.gmtime(now))}. "
                f"מצב צל: שום דבר לא נקנה.</p><table>{lines}</table>"
                f"<p><a href='https://polymarket.com/event/{html.escape(tg.get('slug') or '')}'>השוק בפולימרקט</a></p>")
        try:
            self.mail(f"[AI-SCAN] {tg['name'].title()}: {mdl} — {it['title'][:60]}", body)
        except Exception as e:
            log.warning("aiscan mail: %s", e)
            return False
        with self.lock:
            self.db.execute("UPDATE aiscan_signals SET mailed=1 WHERE id IN (%s)" % ",".join(str(int(r["id"])) for r in rows))
            self.db.commit()
        return True

    # --- prices ---
    def best(self, token):
        if self._books:
            return self._books(token)
        from .papertests import CLOB
        try:
            b = self.T.get(f"{CLOB}/book?token_id={token}", timeout=10) or {}
            bid = max((float(x["price"]) for x in b.get("bids") or []), default=None)
            ask = min((float(x["price"]) for x in b.get("asks") or []), default=None)
            return bid, ask
        except Exception:
            return None, None

    def history(self, token, start, end):
        if self._history:
            return self._history(token, start, end)
        from .papertests import CLOB
        try:
            d = self.T.get(f"{CLOB}/prices-history?market={token}&startTs={int(start)}&endTs={int(end)}&fidelity=1", timeout=15) or {}
            return [(float(x["t"]), float(x["p"])) for x in d.get("history") or []]
        except Exception:
            return []

    def before(self, token, now):
        h = self.history(token, now - max(BEFORE) - 120, now)
        return tuple(next((p for t, p in reversed(h) if t <= now - b), None) for b in BEFORE)

    def snap(self, sid, token, after, t0):
        try:
            bid, ask = self.best(token)
            mid = (bid + ask) / 2 if bid is not None and ask is not None else None
            col = {60: "mid_1m", 300: "mid_5m", 900: "mid_15m", 3600: "mid_60m"}[after]
            with self.lock:
                self.db.execute(f"UPDATE aiscan_signals SET {col}=? WHERE id=?", (mid, sid))
                if after == 60:
                    self.db.execute("UPDATE aiscan_signals SET ask_1m=? WHERE id=?", (ask, sid))
                self.db.commit()
            if after == 3600:
                self.jump(sid, token, t0)
        except Exception:
            log.exception("aiscan snap")

    def jump(self, sid, token, t0):
        """At +60 min: the largest move from t0's mid, and the minute the price first stood JUMP over its level 30
        minutes before the sighting (t_jump, maybe before t0)."""
        h = self.history(token, t0 - max(BEFORE), t0 + 3600)
        with self.lock:
            r = self.db.execute("SELECT mid, p_30m FROM aiscan_signals WHERE id=?", (sid,)).fetchone()
        mid0, base = (r or (None, None))
        base = base if base is not None else (h[0][1] if h else None)
        tj = next((t for t, p in h if base is not None and p >= base + JUMP), None)
        mv = max((abs(p - mid0) for t, p in h if t >= t0), default=None) if mid0 is not None else None
        with self.lock:
            self.db.execute("UPDATE aiscan_signals SET t_jump=?, max_move=? WHERE id=?", (tj, mv, sid))
            self.db.commit()

    def settle(self, now):
        """Each signal's market, once it resolved: 1 (Yes) or 0."""
        from .papertests import GAMMA, resolved_outcome
        with self.lock:
            due = [r[0] for r in self.db.execute("SELECT DISTINCT market FROM aiscan_signals WHERE outcome IS NULL AND ts < ?", (now - 3600,))]
        for i in range(0, len(due), 40):
            got = self.T.get(f"{GAMMA}/markets?limit=100&closed=true&" + "&".join("condition_ids=" + c for c in due[i:i + 40])) or []
            with self.lock:
                for g in got:
                    out = resolved_outcome(g)
                    if out is not None:
                        self.db.execute("UPDATE aiscan_signals SET outcome=? WHERE market=?", (out, g.get("conditionId")))
                self.db.commit()

    def tick(self, now):
        if now - self._markets_at >= MARKETS_EVERY or not self.targets:
            self.refresh_markets(now)
            self.settle(now)
        self.poll(now)

    def loop(self, stop):
        while not stop.is_set():
            t0 = time.time()
            try:
                self.tick(t0)
            except Exception as e:
                log.warning("aiscan: %s", e)
            stop.wait(max(5, POLL - (time.time() - t0)))

    # --- the research route ---
    def view(self, now=None):
        now = now or time.time()
        cols = ("id", "event_id", "model", "conf", "market", "question", "slug", "ts", "best_bid", "best_ask", "mid", "spread", "ask_1m",
                "mid_1m", "mid_5m", "mid_15m", "mid_60m", "max_move", "p_30m", "p_10m", "p_5m", "t_jump", "mailed")
        with self.lock:
            rows = [dict(zip(cols, r)) for r in self.db.execute(f"SELECT {', '.join(cols)} FROM aiscan_signals ORDER BY id DESC LIMIT 50")]
            n_events = self.db.execute("SELECT COUNT(*) FROM aiscan_events").fetchone()[0]
        return {"shadow": AISCAN_SHADOW, "signals": rows, "sources": self.health, "events_seen": n_events,
                "targets": [{"name": t["name"], "min": t["min"], "event": t["event"], "markets": len(t["markets"])} for t in self.targets],
                "card": self.card(now)}

    def card(self, now):
        """The card (set 04.12.2026): one launch (model) is one sample, on its first market; judged at CARD_MIN_EVENTS
        launches and CARD_MIN_WEEKS weeks, whichever is later. Bring it to the owner only if the sighting came no later
        than the jump, or the ask a minute later was still at or under GO_ASK60 (Yes outcomes), on GO_SHARE of launches
        and the mean edge is GO_EDGE or more; dropped if the median sighting is KILL_LATE after the jump and the ask a
        minute later was KILL_ASK60 or more on KILL_SHARE of them."""
        with self.lock:
            rs = self.db.execute("SELECT model, MIN(id), ts, t_jump, ask_1m, outcome FROM aiscan_signals WHERE conf='high' AND ts>=? "
                                 "GROUP BY model ORDER BY ts", (CARD_START,)).fetchall()
        n = len(rs)
        early = sum(1 for r in rs if (r[3] is not None and r[2] <= r[3]) or (r[5] == 1 and r[4] is not None and r[4] <= GO_ASK60))
        edges = [r[5] - r[4] for r in rs if r[5] is not None and r[4] is not None]
        lates = sorted(r[2] - r[3] for r in rs if r[3] is not None)
        late = lates[len(lates) // 2] if lates else None
        dear = sum(1 for r in rs if r[4] is not None and r[4] >= KILL_ASK60)
        weeks = (now - CARD_START) / (7 * 86400)
        ready = n >= CARD_MIN_EVENTS and weeks >= CARD_MIN_WEEKS
        go = ready and n and early / n >= GO_SHARE and edges and sum(edges) / len(edges) >= GO_EDGE
        kill = ready and n and late is not None and late > KILL_LATE and dear / n >= KILL_SHARE
        return {"launches": n, "weeks": round(max(0.0, weeks), 2), "early": early, "median_late_s": late,
                "mean_edge": round(sum(edges) / len(edges), 4) if edges else None,
                "verdict": "waiting" if weeks < 0 else "collecting" if not ready else "to_owner" if go else "drop" if kill else "unclear",
                "rules": {"min_events": CARD_MIN_EVENTS, "min_weeks": CARD_MIN_WEEKS, "go_share": GO_SHARE, "go_ask60": GO_ASK60,
                          "go_edge": GO_EDGE, "kill_late_s": KILL_LATE, "kill_ask60": KILL_ASK60, "kill_share": KILL_SHARE}}


def _c(x):
    return "–" if x is None else f"{x * 100:.0f}¢"
