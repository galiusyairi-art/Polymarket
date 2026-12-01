"""The mentor's signals (the owner, 28.10.2026): Raz Gamliel's messages in his Discord's four main channels,
read, understood and traded in the owner's IBKR account, in a book of their own (beside Atlas' and the owner's).

- parse(): a message into what it asks (pure, no I/O). Two kinds of signals:
  * the detailed one ("ביטקוין שורט / כניסה מיידית / סיכון 0.25% מהתיק / STOP 83200 / TP 65600"): its own
    stop, target and risk (a share of the account), taken as he says;
  * the quick one ("VRT מעל 240 אכנס חצי כמות", "ZETA הפחתתי לכמות קטנה", "XLAB מתחת 3.8 אסגור"): a size in
    words (full, half, a third, small, double) of the owner's own size for a trade, the owner's risk and a
    stop of the owner's (mentor_stop_pct), at a price when he names one.
  The rest (what he watches, what he holds, what happened) is information: recorded, never traded. A message
  that names a stock and nothing clear about it waits for the owner.
- Mentor: the messages coming in (the inbox, the paste box), each signal kept with what was done about it,
  the price triggers watched every second, and the orders themselves (in Atlas' IBKR state, strategy
  "mentor", so fills, stops, mails and the dashboard follow them as every order).

The owner's rules of 01.12.2026 (1.493):
- gold, bitcoin, ethereum and silver are traded through an ETF (PROXIES: GDX, BITX, ETHU, AGQ), long or short (a short
  sells the ETF itself). His levels are the underlying's: a trigger watches the underlying's own price (Yahoo, every
  POLL seconds while one is armed); his target (and his stop, shown) are mapped to the ETF by the ETF's beta to it
  (etf_now x exp(beta x ln(level / underlying_now)), the slope of 60 days' daily log returns, once a day);
- every trade's stop is IBKR's own trailing stop of mentor_trail_pct (5%), whatever stop he gives (his is recorded,
  for information). A risk of the account he names sizes the trade by that stop: net_liq x risk / (price x 5%);
- by New York's sessions: the regular one at the market; the pre-market (4:00) and after the close (to 20:00) a
  marketable limit that may fill outside the regular hours (IBKR takes no market order there); the stop and the
  target active there too. Outside them (the night, the weekend, a holiday) a signal is "queued" and sent when the
  pre-market opens; a trigger may fire in the pre-market and after the close as in the session.
"""

import datetime as dt
import hashlib
import json
import logging
import math
import os
import re
import threading
import time
import urllib.request

log = logging.getLogger("polybot")

# The four he trades in his futures channel that are traded, through an ETF (1.493; the owner, 01.12.2026): his
# asset -> (the ETF traded, the underlying's Yahoo symbol his levels are in, the ETF's beta when it can't be measured).
PROXIES = {"GOLD": ("GDX", "GC=F", 1.5), "BTC": ("BITX", "BTC-USD", 2.0), "ETH": ("ETHU", "ETH-USD", 2.0),
           "SILVER": ("AGQ", "SI=F", 2.0)}
# (his other names for them, in English)
PROXY_ALIAS = {"BTCUSD": "BTC", "MBT": "BTC", "XAUUSD": "GOLD", "GC": "GOLD", "MGC": "GOLD", "SI": "SILVER"}
PROXY_NAMES = {"GOLD": "זהב", "BTC": "ביטקוין", "ETH": "אתריום", "SILVER": "כסף"}
# A measured beta is kept within these (a daily close's hour differs between the ETF and its underlying, crypto's
# especially, which pulls the slope down; the three 2x funds are 2x by construction, GDX's is the miners' own)
BETA_BOUNDS = {"GDX": (0.8, 3.0), "BITX": (1.5, 2.5), "ETHU": (1.5, 2.5), "AGQ": (1.5, 2.5)}

# Futures and crypto he trades in his futures channel: recognised; the four above traded through their ETF, the rest not
# yet (the indices, oil).
ASSETS = {"ביטקוין": "BTC", "ביטקויין": "BTC", "ביטכוין": "BTC", "אתריום": "ETH", "את'ריום": "ETH", "זהב": "GOLD",
          "כסף מתכת": "SILVER", "נסדק": "NASDAQ", "נאסדק": "NASDAQ", 'נאסד"ק': "NASDAQ", "נסדאק": "NASDAQ",
          "אס אנד פי": "SPX", "אסנדפי": "SPX", "דאו": "DOW", "ראסל": "RUSSELL", "נפט": "OIL"}
FUTURES = {"BTC", "ETH", "GOLD", "SILVER", "NASDAQ", "SPX", "DOW", "RUSSELL", "OIL", "ES", "MES", "NQ", "MNQ", "YM",
           "MYM", "RTY", "M2K", "GC", "MGC", "SI", "CL", "MCL", "MBT", "XAUUSD", "BTCUSD", "US30", "NAS100", "SPX500"}
NOT_TICKERS = {"STOP", "TP", "SL", "EVERYONE", "HERE", "ATH", "ATL", "EMA", "SMA", "MA", "VWAP", "RSI", "MACD", "ATR",
               "AM", "PM", "OK", "LOL", "THE", "AND", "OR", "IF", "IN", "OUT", "LONG", "SHORT", "BUY", "SELL", "RISK",
               "TARGET", "ENTRY", "USD", "NYSE", "SEC", "FOMC", "CPI", "PPI", "FED", "ETF", "IPO", "CEO", "AI", "TPS",
               "RR", "R", "BE", "TO", "AT", "HOD", "LOD", "PT"}
NUM = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
SIZES = (("שני שליש", 2 / 3), ("כמות כפולה", 2.0), ("כפולה", 2.0), ("כמות מלאה", 1.0), ("מלאה", 1.0),
         ("חצי", 0.5), ("שליש", 1 / 3), ("שלי ש", 1 / 3), ("רבע", 0.25), ("קטנה", 0.25), ("קטן", 0.25))
INFO = re.compile(r"למעקב|ראיתם|מחזיק רק|כרגע מחזיק|שימו לב|על הפרק|התרחיש היחיד|חשוב לציין|לא המלצה|ללמידה")
EXIT = re.compile(r"אסגור|סוגר|סגרתי|יצאתי|יוצא מ|אצא|יציאה מלאה|מוכר הכל|מכרתי הכל|מימשתי הכל|מממש הכל|אממש הכל|סגירה מלאה")
REDUCE = re.compile(r"מפחית|הפחתתי|אפחית|מוריד כמות|הורדתי|מקטין|הקטנתי|צמצמתי|מצמצם|מימשתי|מממש|אממש|מימוש חלקי|לקחתי רווח")
ENTER = re.compile(r"נכנסתי|אכנס|נכנס|בפנים|כניסה|קניתי|קונה|אקנה|הוספתי|מוסיף|אוסיף|לונג|שורט|כמות")
ABOVE = re.compile(r"(?:מעל|פריצה של|פריצת|אם יפרוץ את|אם יפרוץ|אם תפרוץ|מעבר ל)\s*ל?-?\s*\$?" + NUM)
BELOW = re.compile(r"(?:מתחת|אם לא תחזיק|אם לא יחזיק|שבירה של|שבירת|אם ישבור|אם תשבור|אם ירד מתחת|אם תרד מתחת)\s*ל?-?\s*\$?" + NUM)
STOP = re.compile(r"(?:\bSTOP\b|\bSL\b|סטופ)\s*:?\s*-?\s*" + NUM + r"\s*(נקודות|נק'?)?", re.I)
TP = re.compile(r"(?:\bTP\d?\b|טייק(?: פרופיט)?|יעד)\s*:?\s*-?\s*" + NUM + r"\s*(נקודות|נק'?)?", re.I)
RISK = re.compile(r"סיכון\s*(?:של\s*)?" + NUM + r"\s*%|" + NUM + r"\s*%\s*מהתיק")


def _num(s):
    return float(s.replace(",", ""))


def _clean(text):
    text = re.sub(r"https?://\S+", " ", text or "")
    text = re.sub(r"<[@#:][^>]*>|@everyone|@here|@\w+", " ", text)
    return text


def tickers(text):
    """The stocks (and the futures he names in Hebrew) a message names, in order. A ticker of one or two
    letters counts only in capitals (his "be" is a word as often as Bloom Energy)."""
    out = []
    for word, sym in ASSETS.items():
        if word in text:
            out.append((text.index(word), sym))
    for m in re.finditer(r"(?<![A-Za-z$])\$?([A-Za-z]{1,5})(?![A-Za-z])", text):
        w = m.group(1)
        if len(w) <= 2 and not w.isupper():
            continue
        if w.upper() in NOT_TICKERS and not (w.isupper() and w.upper() in ("BE",)):
            continue
        out.append((m.start(), w.upper()))
    seen, res = set(), []
    for _, s in sorted(out):
        if s not in seen:
            seen.add(s)
            res.append(s)
    return res


def size_of(text):
    for word, f in SIZES:
        if word in text:
            return f
    return None


def parse(text, context=None):
    """One message into what it asks: {"kind": enter / reduce / exit / unclear / info, "symbol", "asset":
    stock / future, "side": long / short, "size" (of the owner's size for a trade; None: not said),
    "trigger": {"dir": above / below, "price"} or None, "stop", "stop_pts", "tp", "tp_pts", "risk_pct",
    "detailed"}. context: the symbol of his last message (a message without one is about it)."""
    t = _clean(text)
    syms = tickers(t)
    out = {"kind": "info", "symbol": None, "asset": "stock", "side": "long", "size": size_of(t), "trigger": None,
           "stop": None, "stop_pts": None, "tp": None, "tp_pts": None, "risk_pct": None, "detailed": False}
    m = STOP.search(t)
    if m:
        out["stop_pts" if m.group(2) else "stop"] = _num(m.group(1))
    m = TP.search(t)
    if m:
        out["tp_pts" if m.group(2) else "tp"] = _num(m.group(1))
    m = RISK.search(t)
    if m:
        out["risk_pct"] = _num(m.group(1) or m.group(2))
    if "שורט" in t:
        out["side"] = "short"
    m = ABOVE.search(t)
    if m:
        out["trigger"] = {"dir": "above", "price": _num(m.group(1))}
    m = BELOW.search(t)
    if m and not out["trigger"]:
        out["trigger"] = {"dir": "below", "price": _num(m.group(1))}
    out["detailed"] = bool((out["stop"] or out["stop_pts"]) and (out["risk_pct"] or "כניסה" in t))
    action = "exit" if EXIT.search(t) else "reduce" if REDUCE.search(t) else "enter" if ENTER.search(t) else None
    if INFO.search(t) and not out["detailed"]:
        return out
    if not syms and context and action:
        syms = [context]
    if not syms:
        return out
    out["symbol"] = syms[0]
    out["asset"] = "future" if syms[0] in FUTURES else "stock"
    u = PROXY_ALIAS.get(syms[0], syms[0])
    if u in PROXIES:  # (traded through its ETF; his levels stay the underlying's: 1.493)
        out.update(symbol=PROXIES[u][0], asset="proxy", underlying=u, under_symbol=PROXIES[u][1])
    if len(syms) > 1 and not out["detailed"]:
        out.update(kind="unclear", symbols=syms)
        return out
    out["kind"] = action or ("enter" if out["detailed"] else "unclear")
    return out


def describe(p):
    """What a parsed message means, in a line of Hebrew (for the page and the notes)."""
    if p["kind"] == "info":
        return "מידע / עדכון: לא איתות"
    sym = p.get("symbol") or "?"
    if p.get("asset") == "proxy":  # ("ביטקוין → BITX"; his levels in bitcoin's price: 1.493)
        sym = f"{PROXY_NAMES.get(p['underlying'], p['underlying'])} → {sym}"
    size = {2.0: "כמות כפולה", 1.0: "כמות מלאה", 0.5: "חצי כמות", 0.25: "כמות קטנה"}.get(p.get("size")) or (
        "שליש כמות" if p.get("size") and abs(p["size"] - 1 / 3) < 1e-6 else "שני שליש" if p.get("size") and abs(p["size"] - 2 / 3) < 1e-6 else None)
    trig = p.get("trigger")
    who = f"המחיר של {PROXY_NAMES.get(p['underlying'], p['underlying'])}" if p.get("asset") == "proxy" else "המחיר"
    when = f" כש{who} {'עובר את ' if trig['dir'] == 'above' else 'יורד מתחת ל-'}{trig['price']:g}" if trig else ""
    if p["kind"] == "unclear":
        return f"{', '.join(p.get('symbols') or [sym])}: לא ברור מה לעשות (ממתין להחלטה שלך)"
    if p["kind"] == "exit":
        return f"יציאה מלאה מ-{sym}{when}"
    if p["kind"] == "reduce":
        return f"הקטנה של {sym}{' ל' + size if size else ' (לחצי)'}{when}"
    side = "שורט" if p["side"] == "short" else "לונג"
    bits = [f"{side} {sym}", size or ("לפי הסיכון שלו" if p.get("risk_pct") else "כמות מלאה")]
    if p.get("risk_pct"):
        bits.append(f"סיכון {p['risk_pct']:g}% מהתיק")
    if p.get("stop") or p.get("stop_pts"):  # (his, for information: the stop is always a trailing one, 1.493)
        bits.append((f"הסטופ שלו {p['stop']:g}" if p.get("stop") else f"הסטופ שלו {p['stop_pts']:g} נקודות") + " (למידע)")
    if p.get("tp") or p.get("tp_pts"):
        bits.append(f"יעד {p['tp']:g}" if p.get("tp") else f"יעד {p['tp_pts']:g} נקודות")
    if p.get("asset") == "proxy" and any(p.get(k) for k in ("stop", "stop_pts", "tp", "tp_pts")):
        bits.append(f"המחירים של {PROXY_NAMES.get(p['underlying'], p['underlying'])}")
    bits.append("סטופ נגרר")
    return " · ".join(bits) + when


class NoGateway(ValueError):
    """No connection to IBKR to send on."""


class Mentor:
    """The mentor's signals in the owner's account, through Atlas' IBKR connection and records."""
    KEEP = 300  # messages kept
    WAIT = 3600  # seconds a signal waits for the owner's yes (then it's stale: the price has moved)
    TRIGGER_DAYS = 3  # a "מעל 240 אכנס" stays armed this many days
    CONTEXT = 1800  # seconds his last symbol is what a message without one is about
    MAX_UNITS = 2.0  # (double, at most)
    POLL = 15  # seconds between two reads of an armed signal's price from Yahoo (an underlying's; a stock's outside the session)
    POLL_EVERY = 5  # seconds between two looks of poll() (the live loop calls it every second)
    UNDER_STALE = 900  # seconds an underlying's price may be old (Yahoo's futures are a few minutes late)
    BUFFER = 0.005  # a marketable limit outside the session: this far past the ask (a buy) / the bid (a sale)
    WIDE = 0.02  # an ask / a bid further than this from the last price is not taken for the market's (a thin pre-market)
    BETA_DAYS = 60  # trading days of daily returns the beta is measured on
    QUEUED = "השוק סגור עכשיו: יישלח לבד כשהפרה-מרקט נפתח (04:00 ניו יורק)"
    RETRY_FOR = 3600  # seconds a queued signal is tried again while the gateway is down (then an error, said)

    def __init__(self, atlas):
        self.a = atlas
        self.lock = threading.Lock()
        self.uq = {}  # an underlying's last price: {Yahoo symbol: {"price", "ts" (its time), "read"}}
        self.read = {}  # {symbol: when its price was last read by poll()}
        self.polled = 0.0
        self.fetch = fetch_quote  # (the price now of a Yahoo symbol; tests put their own)
        self.fetch_daily = fetch_daily  # (its daily closes)

    def _state(self):
        return self.a._get("mentor", {"msgs": [], "signals": {}})

    def _save(self, st):
        st["msgs"] = st["msgs"][-self.KEEP:]
        if len(st["signals"]) > self.KEEP:
            for k in sorted(st["signals"], key=lambda k: st["signals"][k]["ts"])[:len(st["signals"]) - self.KEEP]:
                st["signals"].pop(k)
        self.a._set("mentor", st)

    @staticmethod
    def session(now):
        """New York's session now: "pre" (4:00-9:30), "open" (9:30 to the close), "post" (the close to 20:00) or "closed"
        (the night, the weekend, a holiday), by the market's own calendar (its holidays and early closes)."""
        from .atlas import session_of
        return session_of(now)

    def trail_pct(self):
        return float(self.a.settings().get("mentor_trail_pct") or 5.0)

    # ---------- in ----------
    def receive(self, text, author=None, source="inbox", msg_id=None, now=None, run=True):
        """A message from the mentor's channels: recorded, understood, and (by the settings) traded at once,
        armed on its price, queued for the pre-market, or left for the owner. The signal's record."""
        now = now or time.time()
        text = (text or "").strip()
        if not text:
            raise ValueError("הודעה ריקה")
        S = self.a.settings()
        who = (S.get("mentor_author") or "").strip()
        msg_id = msg_id or hashlib.sha1(f"{author}|{text}".encode()).hexdigest()[:16]
        with self.lock:
            st = self._state()
            if any(m["id"] == msg_id and now - m["ts"] < 3600 for m in st["msgs"]):
                return {"duplicate": True, "id": msg_id}
            last = next((m for m in reversed(st["msgs"]) if m.get("symbol") and now - m["ts"] <= self.CONTEXT), None)
            p = parse(text, last and last["symbol"])
            # (a proxy's message is remembered by its underlying: his next line's price is bitcoin's, not BITX's)
            msg = {"id": msg_id, "ts": now, "author": author, "text": text[:2000], "source": source, "kind": p["kind"],
                   "symbol": p.get("underlying") or p.get("symbol")}
            st["msgs"].append(msg)
            sig = {**p, "id": msg_id, "ts": now, "text": text[:600], "what": describe(p), "status": "info", "why": None}
            if author and who and who.lower() not in author.lower() and source == "inbox":
                sig.update(status="ignored", why=f"לא של {who}")
            elif p["kind"] == "info":
                pass
            elif p["asset"] == "future" or (p["side"] == "short" and p["asset"] != "proxy"):
                sig.update(status="unsupported", why="חוזים / שורט במניות: עוד לא נכנסים אוטומטית (זהב, כסף, ביטקוין ואתריום כן, דרך ה-ETF)")
            elif not S.get("mentor_on", True):
                sig.update(status="off", why="המסחר לפי המנטור כבוי בהגדרות")
            elif p["kind"] == "unclear" or not S.get("mentor_auto", True):
                sig.update(status="waiting", why=None if p["kind"] != "unclear" else "לא ברור מה לעשות")
            elif p["trigger"]:
                sig.update(status="armed")
            elif self.session(now) == "closed":
                sig.update(status="queued", why=self.QUEUED)
            else:
                sig.update(status="go")
            st["signals"][msg_id] = sig
            self._save(st)
        if sig["status"] != "ignored":  # (a mail of it, by Atlas' mail settings: the owner, 02.11.2026)
            try:
                with self.a.mentor_mail_lock:
                    q = self.a._get("mentor_mails", []) or []
                    q.append({"ts": now, "text": text[:2000], "author": author, "symbol": sig.get("symbol"),
                              "status": sig["status"], "what": sig.get("what"), "why": sig.get("why")})
                    self.a._set("mentor_mails", q[-50:])
            except Exception as e:
                log.warning("mentor mail queue: %s", e)
        if sig["status"] not in ("info", "ignored"):
            self.a.note("mentor", f"🎓 המנטור: {sig.get('symbol') or ''}", f"{sig['what']}" + (f" · {sig['why']}" if sig.get("why") else ""), now=now)
        if sig["status"] == "go" and run:
            threading.Thread(target=self.execute, args=(msg_id,), daemon=True, name="mentor-go").start()
        return sig

    def decide(self, sig_id, yes, size=None, now=None):
        """The owner on a signal that waits: do it (at the size he picks, for one that wasn't clear) or not."""
        now = now or time.time()
        with self.lock:
            st = self._state()
            sig = st["signals"].get(sig_id)
            if not sig or sig["status"] not in ("waiting", "armed", "queued", "unsupported", "off"):
                raise ValueError("האיתות הזה כבר לא ממתין")
            if not yes:
                sig.update(status="declined", why="ויתרת", decided=now)
                self._save(st)
                return sig
            if sig["status"] == "unsupported":
                raise ValueError("עוד אי אפשר לבצע את זה אוטומטית (חוזים / שורט במניות)")
            if sig["status"] == "queued":
                raise ValueError("האיתות כבר בתור: יישלח לבד כשהפרה-מרקט נפתח")
            if sig["kind"] == "unclear":
                sig.update(kind="enter", size=float(size or 1.0))
                sig["what"] = describe(sig)
            state = "armed" if sig.get("trigger") else "queued" if self.session(now) == "closed" else "go"
            sig.update(status=state, why=self.QUEUED if state == "queued" else None, decided=now)
            self._save(st)
        if sig["status"] == "go":
            return self.execute(sig_id, now)
        return sig

    # ---------- the account ----------
    def _orders(self, st_ib, sym, mode):
        return [o for o in st_ib["orders"].values() if o.get("strategy") == "mentor" and o["symbol"] == sym
                and o.get("mode", "paper") == mode and o["status"] in ("sent", "open") and not o.get("exit_sent")]  # (being sold: gone)

    def units(self, sym, st_ib=None, mode=None):
        st_ib = st_ib or self.a._get("ibkr", {"orders": {}})
        mode = mode or self.a.settings().get("ibkr_mode", "paper")
        return sum(o.get("units") or 0 for o in self._orders(st_ib, sym, mode))

    def _quote(self, gw, sym, now, sess="open"):
        """The ETF's / the stock's quote now ({"price", and IBKR's "bid" / "ask" / "last" when it has them}): IBKR's,
        else the last one kept (5 minutes); outside the session, Yahoo's as a last resort."""
        try:
            q = gw.quote(sym, now)
        except Exception:
            q = None
        if q:
            self.a.quotes[sym] = q
            return q
        q = self.a.quotes.get(sym)
        if q and now - q.get("ts", 0) <= 300:
            return q
        if sess != "open":
            try:
                x = self.fetch(sym)
            except Exception as e:
                log.warning("Mentor: Yahoo %s: %s", sym, e)
                x = None
            if x and now - x["ts"] <= 300:
                return {"price": x["price"], "ts": x["ts"], "source": "yahoo"}
        raise ValueError(f"אין מחיר עדכני ל-{sym}")

    def _price(self, gw, sym, now):
        return self._quote(gw, sym, now)["price"]

    def marketable(self, q, action):
        """A limit that fills at once outside the session: a buy BUFFER over the ask (else the last price), a sale under
        the bid (else the last). An ask or a bid WIDE away from the last price isn't the market's: the last is taken."""
        price = q.get("last") or q["price"]
        if action == "BUY":
            ask = q.get("ask")
            base = ask if ask and price <= ask <= price * (1 + self.WIDE) else price
            return _tick(base * (1 + self.BUFFER))
        bid = q.get("bid")
        base = bid if bid and price * (1 - self.WIDE) <= bid <= price else price
        return _tick(base * (1 - self.BUFFER))

    # ---------- the underlying (a proxy's) ----------
    def under_now(self, ysym, now):
        """An underlying's price now: poll()'s last read when fresh, else read now."""
        q = self.uq.get(ysym)
        if not (q and now - q["read"] <= 60):
            x = self.fetch(ysym)
            q = self.uq[ysym] = {"price": x["price"], "ts": x["ts"], "read": now}
        if now - q["ts"] > self.UNDER_STALE:
            raise ValueError(f"אין מחיר עדכני ל-{ysym} (האחרון לפני {int((now - q['ts']) // 60)} דקות)")
        return q["price"]

    def beta(self, etf, now):
        """The ETF's beta to its underlying: the slope of their daily log returns over BETA_DAYS trading days, measured
        once a New York day (kept within BETA_BOUNDS); the fund's own multiple when it can't be measured (tried again
        within the hour). {"beta", "raw", "n", "day", "source": "ols" / "fallback"}."""
        B = self.a._get("mentor_beta", {}) or {}
        b = B.get(etf)
        day = dt.datetime.fromtimestamp(now, a_ny()).date().isoformat()
        if b and b.get("day") == day and (b.get("source") == "ols" or now - b.get("ts", 0) < 3600):
            return b
        under, fallback = next((y, f) for e, y, f in PROXIES.values() if e == etf)
        raw, n = None, 0
        try:
            raw, n = ols_beta(self.fetch_daily(etf), self.fetch_daily(under), self.BETA_DAYS)
        except Exception as e:
            log.warning("Mentor: the beta of %s: %s", etf, e)
        lo, hi = BETA_BOUNDS[etf]
        ok = raw is not None and n >= 30
        b = {"beta": round(min(hi, max(lo, raw)), 3) if ok else fallback, "raw": raw and round(raw, 3), "n": n, "day": day,
             "ts": now, "source": "ols" if ok else "fallback"}
        B[etf] = b
        self.a._set("mentor_beta", B)
        return b

    def levels(self, sig, price, now):
        """His levels for the trade at `price` (the ETF's / the stock's now): his target and his stop (from his points
        too: from the underlying's price now), mapped to the ETF for a proxy. {"tp", "his_stop", "under", "beta",
        "tp_under", "his_under"}, or {"skip": why} when his stop is already past the price."""
        k = -1 if sig.get("side") == "short" else 1
        proxy = sig.get("asset") == "proxy"
        if proxy and not any(sig.get(x) for x in ("stop", "stop_pts", "tp", "tp_pts")):
            try:  # (no level of his to map: the underlying's price only kept, never a reason not to enter)
                u = self.under_now(sig["under_symbol"], now)
            except Exception as e:
                log.warning("Mentor: %s: %s", sig["under_symbol"], e)
                u = None
            return {"tp": None, "his_stop": None, "under": u, "beta": None, "beta_source": None, "tp_under": None, "his_under": None}
        if proxy:
            u = self.under_now(sig["under_symbol"], now)
            b = self.beta(sig["symbol"], now)
            m = lambda lvl: price * math.exp(b["beta"] * math.log(lvl / u))
        else:
            u, b, m = price, None, (lambda lvl: lvl)
        his = sig.get("stop") or (u - k * sig["stop_pts"] if sig.get("stop_pts") else None)
        tp_u = sig.get("tp") or (u + k * sig["tp_pts"] if sig.get("tp_pts") else None)
        if his is not None and (his - u) * k >= 0:
            return {"skip": f"הסטופ שלו ({his:,.2f}) כבר {'מתחת ל' if k < 0 else 'מעל ל'}מחיר עכשיו ({u:,.2f}): לא נכנסים"}
        tp = round(m(tp_u), 2) if tp_u and tp_u > 0 else None
        if tp and (tp - price) * k <= 0:
            tp = None
        return {"tp": tp, "his_stop": round(m(his), 2) if his and his > 0 else None, "under": u if proxy else None,
                "beta": b and b["beta"], "beta_source": b and b["source"], "tp_under": tp_u, "his_under": his}

    def execute(self, sig_id, now=None):
        """Do a signal now (its price, if it had one, was reached): the record says what was done and why."""
        now = now or time.time()
        with self.lock:
            st = self._state()
            sig = st["signals"].get(sig_id)
            if not sig or sig["status"] not in ("go", "armed", "queued"):
                return sig
            was = sig["status"]
            sig["status"] = "running"
            self._save(st)
        try:
            done = self._do(sig, now)
            sig.update(status=done.pop("status", "done"), why=done.pop("why", None), result=done, done=now)
        except NoGateway as e:
            first = sig.get("queued_try") or now
            if was == "queued" and now - first < self.RETRY_FOR:
                # (sent from the queue at the pre-market's start, the gateway not up yet: tried again a minute later, for an hour)
                sig.update(status="queued", why=f"אין חיבור לאינטראקטיב, ינסה שוב בעוד דקה: {e}"[:300], queued_try=first,
                           retry_at=now + 60)
            else:
                sig.update(status="error", why=f"{e}"[:300], done=now)
                self.a.ibkr_alert("איתות של המנטור", str(e), sig.get("symbol"), now)
        except Exception as e:
            sig.update(status="error", why=f"{e}"[:300], done=now)
            self.a.ibkr_alert("איתות של המנטור", str(e), sig.get("symbol"), now)
        with self.lock:
            st = self._state()
            st["signals"][sig_id] = sig
            self._save(st)
        if was == "queued" and sig["status"] == "queued":
            return sig  # (tried again in a minute: not said every minute)
        icon = {"done": "✅", "skipped": "⏭️", "error": "⚠️", "queued": "🕓"}.get(sig["status"], "•")
        self.a.note("mentor", f"{icon} המנטור · {sig.get('symbol')}", f"{sig['what']}" + (f" · {sig['why']}" if sig.get("why") else ""),
                    "bad" if sig["status"] == "error" else "info", now=now)
        return sig

    def _do(self, sig, now):
        a = self.a
        S = a.settings()
        mode = S.get("ibkr_mode", "paper")
        sym = sig["symbol"]
        sess = self.session(now)
        if sess == "closed":  # (the night, the weekend, a holiday: it goes when the pre-market opens)
            return {"status": "queued", "why": self.QUEUED}
        with a.ib_lock:
            try:
                gw = a._gateway()
            except ValueError as e:
                raise NoGateway(str(e))
            st_ib = a._get("ibkr", {"orders": {}})
            mine = self._orders(st_ib, sym, mode)
            have = sum(o.get("units") or 0 for o in mine)
            if sig["kind"] == "enter":
                out = self._enter(gw, st_ib, sig, mine, have, mode, now, sess)
            else:
                if not mine:
                    return {"status": "skipped", "why": f"אין לנו פוזיציה של המנטור ב-{sym}"}
                keep = 0.0 if sig["kind"] == "exit" else (sig["size"] if sig.get("size") is not None else have / 2)
                if keep >= have - 1e-9:
                    return {"status": "skipped", "why": "כבר בכמות הזאת או פחות"}
                out = self._sell(gw, st_ib, mine, 1 - keep / have, now, sig, sess)
            a._set("ibkr", st_ib)
            a._read_account(gw, mode, now)
        return out

    def _enter(self, gw, st_ib, sig, mine, have, mode, now, sess):
        a, S, sym = self.a, self.a.settings(), sig["symbol"]
        short = sig.get("side") == "short"
        k = -1 if short else 1
        if any((o.get("side") == "short") != short for o in mine):
            return {"status": "skipped", "why": f"יש לנו {'לונג' if short else 'שורט'} של המנטור ב-{sym}: קודם יוצאים ממנו"}
        pos = next((p for p in (a.status.get("ibkr_acct") or {}).get("positions") or [] if p["symbol"] == sym), None)
        if pos and pos["shares"] * k < 0:  # (a sale against a long held closes it, never opens a short; and a buy, a short's)
            return {"status": "skipped", "why": f"בחשבון יש {sym} בכיוון ההפוך ({pos['shares']:g} מניות): הוראה בכיוון הזה הייתה סוגרת אותה"}
        want = min(self.MAX_UNITS, sig["size"] if sig.get("size") is not None else 1.0)
        add = want - have
        if add <= 1e-9:
            return {"status": "skipped", "why": "כבר בפנים בכמות הזאת"}
        q = self._quote(gw, sym, now, sess)
        price = q["price"]
        lv = self.levels(sig, price, now)
        if lv.get("skip"):
            return {"status": "skipped", "why": lv["skip"]}
        pct = self.trail_pct()
        per = price * pct / 100  # (what a share loses at the trailing stop from the entry)
        size, risk_cap = S.get("live_size") or 0, S.get("live_risk") or 0
        if sig.get("risk_pct"):  # (his risk of the account, at the trailing stop's distance: the owner, 01.12.2026)
            worth = (a.status.get("ibkr_acct") or {}).get("net_liq") or 0
            if not worth:
                return {"status": "error", "why": "אין שווי חשבון לחישוב הסיכון"}
            qty = int(worth * sig["risk_pct"] / 100 / per)
            qty = min(qty, int(min(worth, 50_000.0) // price))  # (a typo's guard)
        else:
            qty = int(size * add // price)
            if risk_cap:  # (the owner's most a trade may lose, for the size he gave)
                qty = min(qty, int(risk_cap * add // per))
        if qty < 1:
            return {"status": "skipped", "why": f"פחות ממניה אחת: מניה עולה ${price:,.2f}, הסכום לטרייד ${size:,.0f}"
                    + (f", הסיכון המקסימלי ${risk_cap:,.0f}" if risk_cap else "")}
        stop = _tick(price * (1 - k * pct / 100))  # (where IBKR's trailing stop starts)
        act = "SELL" if short else "BUY"
        limit = None if sess == "open" else self.marketable(q, act)
        ids = gw.place_mentor(sym, act, qty, ("market", None) if limit is None else ("limit", limit), pct, lv["tp"], stop)
        answer = {x: ids.pop(x) for x in ("status", "confirmed", "note") if x in ids}
        key = f"mentor:{sym}:{sig['id']}"
        st_ib["orders"][key] = {"key": key, "strategy": "mentor", "symbol": sym, "side": "short" if short else "long", "qty": qty,
                                "stop": stop, "stop0": stop, "order": None, "ceiling": None, "target": lv["tp"], "rr": None,
                                "trail": None, "trail_pct": pct, "ids": ids, "status": "sent", "sent": now, "units": round(add, 4),
                                "signal_day": dt.datetime.fromtimestamp(now, a_ny()).date().isoformat(), "mode": mode,
                                "manual": "mentor", "signal": sig["id"], "session": sess, "limit": limit, "ref": round(price, 4),
                                "his_stop": lv["his_stop"], "ib_status": answer.get("status"),
                                "proxy": {"of": sig["underlying"], "symbol": sig["under_symbol"], "under": lv["under"],
                                          "beta": lv["beta"], "beta_source": lv["beta_source"], "tp": lv["tp_under"],
                                          "stop": lv["his_under"]} if sig.get("asset") == "proxy" else None}
        log.warning("Mentor: %s %s %d shares (%s), trailing %.1f%% from %.2f%s", act, sym, qty, sess, pct, stop,
                    f", target {lv['tp']:.2f}" if lv["tp"] else "")
        return {"order": key, "qty": qty, "side": "short" if short else "long", "price": round(price, 2), "stop": stop,
                "trail_pct": pct, "target": lv["tp"], "his_stop": lv["his_stop"], "limit": limit, "under": lv["under"],
                "beta": lv["beta"], "at": "now" if limit is None else sess}

    def _sell(self, gw, st_ib, mine, part, now, sig, sess="open"):
        """part of the mentor's shares in a symbol sold (a short's bought back; the latest first), at the market in the
        session, by a marketable limit before and after it; the stops resting on what is left made smaller, so nothing
        is ever sold twice."""
        a = self.a
        sold, cancelled = 0, 0
        for o in [x for x in mine if x["status"] == "sent"]:
            if part >= 1 - 1e-9:  # (out before it came in: the entry cancelled)
                gw.cancel(o["ids"]["parent"])
                o.update(status="skipped", why="המנטור יצא לפני שנכנסנו")
                cancelled += 1
        held = [x for x in mine if x["status"] == "open" and (x.get("filled") or 0) > 0]
        total = sum(x["filled"] for x in held)
        left = int(round(total * part)) if part < 1 - 1e-9 else total
        if left < 1 and not cancelled:
            return {"status": "skipped", "why": "פחות ממניה אחת למכור"}
        q = self._quote(gw, sig["symbol"], now, sess) if held and left > 0 and sess != "open" else None
        for o in sorted(held, key=lambda x: -x["sent"]):
            if left <= 0:
                break
            take = min(o["filled"], left)
            act = "BUY" if o.get("side") == "short" else "SELL"
            limit = self.marketable(q, act) if q else None
            sid = gw.market(o["symbol"], act, take) if limit is None else gw.limit_ext(o["symbol"], act, take, limit)
            if take >= o["filled"]:
                for leg in ("target", "stop"):
                    if o["ids"].get(leg):
                        gw.cancel(o["ids"][leg])
                o["ids"]["exit"], o["exit_sent"], o["exit_why"], o["exit_limit"] = sid, now, "mentor", limit
            else:  # (part of this order: its own record for the shares sold, the rest's stop made smaller)
                rest = o["filled"] - take
                for leg in ("target", "stop"):
                    if o["ids"].get(leg):
                        gw.modify(o["ids"][leg], totalQuantity=float(rest))
                k = f"{o['key']}:part{int(now)}"
                share = take / o["filled"]
                st_ib["orders"][k] = {**o, "key": k, "qty": take, "filled": take, "units": round((o.get("units") or 0) * share, 4),
                                      "risk_usd": round((o.get("risk_usd") or 0) * share, 2),
                                      "ids": {"parent": None, "exit": sid}, "exit_sent": now, "exit_why": "mentor", "exit_limit": limit}
                o.update(filled=rest, qty=rest, units=round((o.get("units") or 0) * (1 - share), 4),
                         risk_usd=round((o.get("risk_usd") or 0) * (1 - share), 2))
            sold += take
            left -= take
        log.warning("Mentor: %s out of %d shares (%s, %s)", sig["symbol"], sold, sig["kind"], sess)
        return {"sold": sold, "cancelled": cancelled, "at": "now" if sess == "open" else sess}

    # ---------- every second ----------
    def watch(self):
        """The stocks whose prices the armed signals wait on (IBKR's stream in the session; a proxy's underlying is
        poll()'s)."""
        return {s["symbol"] for s in self._state()["signals"].values() if s["status"] == "armed" and s.get("symbol")
                and s.get("asset") != "proxy"}

    def _trigger_price(self, s, now):
        """The price an armed signal's level is in, when fresh: a proxy's underlying's, else the stock's."""
        if s.get("asset") == "proxy":
            q = self.uq.get(s.get("under_symbol"))
            return q["price"] if q and now - q["read"] <= 60 and now - q["ts"] <= self.UNDER_STALE else None
        q = self.a.quotes.get(s["symbol"])
        return q["price"] if q and now - q.get("ts", 0) <= 30 else None

    def poll(self, now=None):
        """Every few seconds (the live loop): the prices the armed signals wait on that IBKR's stream doesn't bring, read
        every POLL seconds while one is armed: a proxy's underlying (Yahoo), and outside the regular session a stock's
        (IBKR's quote, else Yahoo's). Then the armed and the queued against them (tick). Nothing at night."""
        now = now or time.time()
        if now - self.polled < self.POLL_EVERY:
            return []
        self.polled = now
        sess = self.session(now)
        if sess == "closed":
            return []
        sigs = [s for s in self._state()["signals"].values() if s["status"] in ("armed", "queued")]
        if not sigs:
            return []
        for s in sigs:
            if s.get("asset") == "proxy":
                try:
                    self.beta(s["symbol"], now)  # (measured ahead, once a day: never at the trigger's second)
                except Exception as e:
                    log.warning("Mentor: the beta of %s: %s", s["symbol"], e)
            if s["status"] != "armed":
                continue
            proxy = s.get("asset") == "proxy"
            sym = s.get("under_symbol") if proxy else s.get("symbol")
            if not sym or (not proxy and sess == "open") or now - self.read.get(sym, 0) < self.POLL:
                continue
            self.read[sym] = now
            try:
                if proxy:
                    x = self.fetch(sym)
                    self.uq[sym] = {"price": x["price"], "ts": x["ts"], "read": now}
                    continue
                gw = self.a.ibkr
                q = None
                if gw is not None and gw.connected():
                    try:
                        q = gw.quote(sym, now)
                    except Exception:
                        q = None
                if not q:
                    x = self.fetch(sym)
                    q = {"price": x["price"], "ts": now, "bars": [], "source": "yahoo"} if now - x["ts"] <= 120 else None
                if q:
                    self.a.quotes[sym] = q
            except Exception as e:
                log.warning("Mentor: the price of %s: %s", sym, e)
        return self.tick(now)

    def tick(self, now=None):
        """The armed signals against the prices now, in the session and in the pre-market and after the close: each
        reached, done; the queued ones sent once a session is on; the stale ones (waiting too long for the owner, or
        armed too many days) let go. A queued one never expires: it goes at the next pre-market."""
        now = now or time.time()
        due, changed = [], False
        live = self.session(now) != "closed"
        with self.lock:
            st = self._state()
            for s in st["signals"].values():
                if s["status"] == "waiting" and now - s["ts"] > self.WAIT:
                    s.update(status="expired", why="לא אושר תוך שעה")
                    changed = True
                elif s["status"] == "queued":
                    if live and now >= s.get("retry_at", 0):
                        due.append(s["id"])
                elif s["status"] == "armed":
                    if s["kind"] == "enter" and now - s["ts"] > self.TRIGGER_DAYS * 86400:
                        s.update(status="expired", why=f"המחיר לא הגיע תוך {self.TRIGGER_DAYS} ימים")
                        changed = True
                        continue
                    price = self._trigger_price(s, now) if live else None
                    if price is None:
                        continue
                    T = s["trigger"]
                    if (T["dir"] == "above" and price > T["price"]) or (T["dir"] == "below" and price < T["price"]):
                        due.append(s["id"])
            if changed:
                self._save(st)
        for sid in due:
            self.execute(sid, now)
        return due

    # ---------- the page ----------
    def pending(self, orders, now=None):
        """The mentor's entries not in yet, for his table greyed (as Atlas'): the orders at IBKR waiting to fill, and the
        signals waiting for a price, the pre-market or the owner's yes."""
        now = now or time.time()
        pct = self.trail_pct()
        rows = []
        for o in orders:
            if o.get("strategy") != "mentor" or o["status"] != "sent":
                continue
            q = self.a.quotes.get(o["symbol"])
            rows.append({"key": o["key"], "symbol": o["symbol"], "side": o.get("side") or "long", "qty": o.get("qty"),
                         "kind": "limit" if o.get("limit") else "market", "entry": o.get("limit") or o.get("ref"),
                         "trail": o.get("trail_pct"), "target": o.get("target"), "sent": o["sent"], "stop": o.get("stop"),
                         "price": q and q.get("price"), "ib": o.get("ib_status"), "filled": 0, "state": "sent", "strategy": "mentor"})
        LABEL = {"armed": "⏳ ממתין למחיר", "queued": "🕓 יישלח בפתיחת הפרה-מרקט (04:00)", "waiting": "✋ מחכה לאישור שלך",
                 "go": "📤 נשלח עכשיו", "running": "📤 נשלח עכשיו"}
        for s in sorted(self._state()["signals"].values(), key=lambda s: -s["ts"]):
            if s.get("kind") != "enter" or s["status"] not in LABEL:
                continue
            T, proxy = s.get("trigger"), s.get("asset") == "proxy"
            name = PROXY_NAMES.get(s.get("underlying"), s.get("underlying")) if proxy else s.get("symbol")
            label = LABEL[s["status"]] + (f": {name} {'מעל' if T['dir'] == 'above' else 'מתחת ל-'}{T['price']:,.2f}" if T else "")
            q = self.a.quotes.get(s.get("symbol") or "")
            rows.append({"key": f"mn:{s['id']}", "mn": s["id"], "symbol": s.get("symbol") or "?", "side": s.get("side") or "long",
                         "qty": None, "kind": "trigger" if T else "market", "entry": None, "trail": pct, "target": None,
                         "sent": s["ts"], "stop": None, "price": q and q.get("price"), "state": s["status"], "label": label,
                         "strategy": "mentor", "why": s.get("what")})
        return rows

    def view(self, live=None):
        st = self._state()
        sigs = sorted(st["signals"].values(), key=lambda s: -s["ts"])
        return {"signals": sigs[:60], "waiting": [s for s in sigs if s["status"] == "waiting"],
                "armed": [s for s in sigs if s["status"] == "armed"], "queued": [s for s in sigs if s["status"] == "queued"],
                "last": st["msgs"][-1]["ts"] if st["msgs"] else None,
                "count": len(st["msgs"]), "inbox": bool(os.environ.get("MENTOR_INBOX_TOKEN")),
                "trail_pct": self.trail_pct(), "beta": self.a._get("mentor_beta", {}) or {},
                "proxies": {u: {"etf": e, "under": y, "name": PROXY_NAMES[u]} for u, (e, y, _) in PROXIES.items()}}


def _tick(price):
    """A price on IBKR's grid (cents from $1 up)."""
    return round(float(price), 2 if price >= 1 else 4)


def ols_beta(etf, under, days=60):
    """The slope of the ETF's daily log returns on its underlying's, over the last `days` returns of the days both have
    a close ({date: close} each). (beta, the returns it's measured on); beta None when it can't be."""
    common = sorted(set(etf) & set(under))[-(days + 1):]
    xs, ys = [], []
    for d0, d1 in zip(common, common[1:]):
        if under[d0] > 0 and under[d1] > 0 and etf[d0] > 0 and etf[d1] > 0:
            xs.append(math.log(under[d1] / under[d0]))
            ys.append(math.log(etf[d1] / etf[d0]))
    n = len(xs)
    if n < 2:
        return None, n
    mx, my = sum(xs) / n, sum(ys) / n
    var = sum((x - mx) ** 2 for x in xs)
    if var <= 0:
        return None, n
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var, n


def _chart(symbol, query):
    req = urllib.request.Request(f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?{query}",
                                 headers={"User-Agent": "Mozilla/5.0 (polybot research)"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())["chart"]["result"][0]


def fetch_quote(symbol):
    """The price now of a Yahoo symbol (an underlying: "BTC-USD", "GC=F"; or a stock, its trading outside the session
    included): {"price", "ts": the time of that price}."""
    res = _chart(symbol, "range=1d&interval=1m&includePrePost=true")
    meta = res.get("meta") or {}
    price, at = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
    q = res["indicators"]["quote"][0]
    last = next(((ts, q["close"][i]) for i, ts in reversed(list(enumerate(res.get("timestamp") or []))) if q["close"][i] is not None), None)
    if last and (price is None or not at or last[0] > at):  # (a trade after the regular session's last: the price now)
        at, price = last
    if price is None:
        raise ValueError(f"{symbol}: no price")
    return {"price": float(price), "ts": float(at or time.time())}


def fetch_daily(symbol):
    """A Yahoo symbol's daily closes of the last six months, {UTC date: close} (a stock's day and crypto's both by the
    date their bar is stamped with)."""
    res = _chart(symbol, "range=6mo&interval=1d")
    closes = res["indicators"]["quote"][0]["close"]
    return {dt.datetime.fromtimestamp(ts, dt.timezone.utc).date().isoformat(): float(c)
            for ts, c in zip(res.get("timestamp") or [], closes) if c is not None}


def a_ny():
    from .atlas import NY
    return NY
