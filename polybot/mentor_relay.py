"""1.531, the owner's yes (09.12.2026): the relay's heartbeat and canary. DETECTION ONLY: nothing here trades.

His Discord messages reach us only through the owner's Android phone (MacroDroid: a Discord notification → a POST to
/api/atlas/mentor/inbox). On 09.12 messages were missed twice: the phone offline (01:41-21:03), and Discord open on it
(no notification, 21:17-21:46). The server never knew.

1. The heartbeat: the phone POSTs /api/atlas/mentor/heartbeat every few minutes (the inbox's own key). No beat for
   HEARTBEAT_MAX inside the active hours: one urgent mail per outage, and one "✅" when beats come back.
2. The canary: every CANARY_EVERY inside the active hours, the server posts "🐤 בדיקת ממסר <id>" to the owner's own
   Discord server (its webhook URL: the Fly secret CANARY_WEBHOOK_URL, never printed or logged). The phone forwards it
   like any notification; it arrives at the inbox, is recorded with its delay and goes nowhere else (never a mentor
   message, never mailed, never traded). Not back within CANARY_WAIT: one urgent mail per outage.

State: atlas_kv "mentor_relay" (persisted)."""
import datetime as dt
import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

log = logging.getLogger("polybot.mentor_relay")
IL = ZoneInfo("Asia/Jerusalem")
KEY = "mentor_relay"
HEARTBEAT_MAX = 40 * 60  # seconds with no beat before the relay is called silent (the chaos review: Android's Doze
#                          stretches a 5-minute macro to 9-15+ minutes; at 15 a flapping phone mailed ~127 times a day)
BACK_MIN = 30 * 60  # (a "✅" only for an outage mailed and at least this long)
MAIL_CAP = 6  # (the relay's mails a day, the count kept; past it: the page and one note)
GRACE = 15 * 60  # seconds after the server's start before anything is judged
CANARY_EVERY = 30 * 60
CANARY_WAIT = 5 * 60
INBOX_KEEP = 200  # (1.532: the inbox's authenticated requests kept, the last of them)
INBOX_KEY = "mentor_inbox_log"  # (their own atlas_kv key, never mentor_relay's: the chaos review of 1.532)
BAD_EVERY = 60  # seconds: a wrong key's count written at most this often
CANARY_RX = re.compile(r"🐤\s*בדיקת\s+ממסר\s+([0-9a-f]{6,16})")
USERNAME = "Atlas canary"
DAYS = (6, 0, 1, 2, 3, 4)  # (Python's weekday: Sunday to Friday; Saturday off)
WHY_CANARY = ("הטלפון לא מחובר לאינטרנט · דיסקורד פתוח על הטלפון (ואז הוא לא מקפיץ התראות) · ההרשאה של MacroDroid "
              "לקרוא התראות כבויה · אנדרואיד סגר את MacroDroid")


def _hm(v, end=False):
    h, m = (int(x) for x in str(v).split(":"))
    return h * 60 + m if not (end and h == 24) else 24 * 60


def valid_hm(v, end=False):
    """"HH:MM" (00:00-23:59, and 24:00 for an end)."""
    v = str(v or "").strip()
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v) and not (end and v == "24:00"):
        raise ValueError("שעה לא תקינה (למשל 07:00, או 24:00 לסוף היום)")
    return v


class Relay:
    def __init__(self, mentor):
        self.m = mentor
        self.a = mentor.a
        self.lock = threading.Lock()
        self.log_lock = threading.Lock()  # (1.532: the inbox's log; never self.lock)
        self.bad, self.bad_saved = None, 0.0
        self.first = None  # (the first watch after the server's start: the grace counts from it)
        self.sending = False
        self.post = self._post  # (tests put their own)

    # ---------- the state ----------
    def _state(self):
        st = self.a._get(KEY, None)
        if not isinstance(st, dict):
            st = {}
        st.setdefault("beat", {})
        st.setdefault("canary", {})
        st.setdefault("out", {})
        return st

    def _save(self, st):
        self.a._set(KEY, st)

    def active(self, now, S=None):
        """Inside the watch: on, a day of his (Sunday to Friday, Saturday too when relay_sat), the hours (Israel)."""
        S = S or self.a.settings()
        if not S.get("relay_watch_on", True):
            return False
        t = dt.datetime.fromtimestamp(now, IL)
        if t.weekday() not in DAYS and not (t.weekday() == 5 and S.get("relay_sat")):
            return False
        mins = t.hour * 60 + t.minute
        try:
            lo, hi = _hm(S.get("relay_from") or "07:00"), _hm(S.get("relay_to") or "24:00", end=True)
        except ValueError:
            lo, hi = 7 * 60, 24 * 60
        return lo <= mins < hi if lo <= hi else (mins >= lo or mins < hi)

    # ---------- the heartbeat ----------
    @staticmethod
    def _out(v):
        """An outage's record: {"at": since when silent, "mailed"} (a bare time before: mailed)."""
        if not v:
            return None
        return v if isinstance(v, dict) else {"at": v, "mailed": True}

    def beat(self, body, now=None, source="beat"):
        """The phone's beat (its key checked by the route). body: {"battery", "last_discord", "note"}, all optional. Every
        authenticated inbox POST (his message, any notification, the canary) is one too (source "inbox")."""
        now = now or time.time()
        body = body if isinstance(body, dict) else {}
        back = None
        with self.lock:
            st = self._state()
            b = st["beat"]
            day = dt.datetime.fromtimestamp(now, IL).date().isoformat()
            silent_from = b.get("last")
            b.update(last=now, today=(b.get("today", 0) + 1) if b.get("day") == day else 1, day=day, source=source)
            for k in ("battery", "last_discord", "note"):
                if body.get(k) not in (None, ""):
                    b[k] = str(body[k])[:80]
            o = self._out(st["out"].get("beat"))
            if o:
                st["out"]["beat"] = None
                if o.get("mailed") and now - (silent_from or o["at"]) >= BACK_MIN:
                    back = now - (silent_from or o["at"])
            self._save(st)
        if back is not None:
            self._back("✅ הממסר חזר", f"הטלפון חזר לדווח (שתק בערך {round(back / 60)} דקות).", now)
        return {"ok": True}

    def _back(self, title, text, now):
        """A "✅": inside the active hours, its own mail; outside, folded into the next relay mail (a day at most)."""
        if self.active(now):
            self._mail(title, text, now)
            return
        with self.lock:
            st = self._state()
            st["fold"] = [x for x in (st.get("fold") or []) if now - x["ts"] < 86400][-5:] + [{"ts": now, "text": f"{title}: {text}"}]
            self._save(st)

    # ---------- the inbox's log (1.532) ----------
    # (the chaos review of 1.532: its own key and its own lock, never mentor_relay's under self.lock (watch() in the
    #  mentor's loop takes it); a request with a wrong / no key keeps nothing of what it carried: a count in memory, its
    #  last time and code, written at most once a minute)
    def _inbox(self):
        L = self.a._get(INBOX_KEY, None)
        L = L if isinstance(L, dict) else {}
        L.setdefault("log", [])
        return L

    def log_inbox(self, code, out=None, author=None, text=None, error=None, now=None):
        """(1.532; 09.12.2026, his messages missed again and nothing on the server to say whether the relay even tried)
        Every authenticated request to the inbox, kept (atlas_kv INBOX_KEY, the last INBOX_KEEP): its time, the HTTP
        answer (200 / 400 / 500), what became of it (canary / duplicate / the signal's status), the author's first 40
        characters, the text's first 60, the error's kind; the day's requests and failures counted. Never the key: never
        read here, and cut out of what is kept if it was in the text."""
        now = now or time.time()
        out = out if isinstance(out, dict) else {}
        result = "canary" if out.get("canary") else "duplicate" if out.get("duplicate") else out.get("status")
        key = os.environ.get("MENTOR_INBOX_TOKEN") or ""

        def cut(v, n):
            v = " ".join(str(v).split()) if v not in (None, "") else ""
            if key and len(key) >= 4:
                v = v.replace(key, "***")
            return v[:n] or None
        e = {"ts": round(now, 1), "code": int(code), "result": result and str(result)[:20], "author": cut(author, 40),
             "text": cut(text, 60), "error": cut(error, 80)}
        day = dt.datetime.fromtimestamp(now, IL).date().isoformat()
        with self.log_lock:
            L = self._inbox()
            L["log"] = L["log"][-(INBOX_KEEP - 1):] + [e]
            d = L.get("day") if (L.get("day") or {}).get("day") == day else {"day": day, "n": 0, "fail": 0}
            d["n"] = d.get("n", 0) + 1
            if int(code) != 200:
                d["fail"] = d.get("fail", 0) + 1
            L["day"] = d
            self.a._set(INBOX_KEY, L)
        return e

    def bad_key(self, code, now=None):
        """A request to the inbox with a wrong key (401) or none set on the server (503): counted in memory (the day's,
        its last time and code), nothing of what it carried kept; written at most once a minute (BAD_EVERY)."""
        now = now or time.time()
        day = dt.datetime.fromtimestamp(now, IL).date().isoformat()
        with self.log_lock:
            b = self.bad
            if b is None:  # (the day's count across a restart)
                b = dict((self._inbox().get("bad") or {}))
            if b.get("day") != day:
                b = {"day": day, "n": 0}
            b.update(n=b.get("n", 0) + 1, last=round(now, 1), code=int(code))
            self.bad = b
            if now - self.bad_saved >= BAD_EVERY:
                self.bad_saved = now
                L = self._inbox()
                L["bad"] = dict(b)
                self.a._set(INBOX_KEY, L)

    def inbox_view(self, now):
        today = dt.datetime.fromtimestamp(now, IL).date().isoformat()
        L = self._inbox()
        d = L.get("day") if (L.get("day") or {}).get("day") == today else {}
        b = self.bad if self.bad is not None else (L.get("bad") or {})
        b = b if b.get("day") == today else {}
        return {"inbox_log": list(reversed(L["log"][-10:])), "inbox_today": d.get("n", 0),
                "inbox_fail_today": d.get("fail", 0) + b.get("n", 0), "inbox_bad_today": b.get("n", 0),
                "inbox_bad_last": b.get("last"), "inbox_bad_code": b.get("code")}

    # ---------- the canary ----------
    def seen(self, text, now=None):
        """A text that is the canary: recorded with its delay, and True (never a mentor message). Else False."""
        m = CANARY_RX.search(text or "")
        if not m:
            return False
        now = now or time.time()
        back = None
        with self.lock:
            st = self._state()
            c = st["canary"]
            sent = (c.get("sent") or {}).get(m.group(1))
            c.update(last_back=now, last_id=m.group(1), delay=round(now - sent, 1) if sent else None)
            if c.get("pending") == m.group(1):
                c["pending"] = None
            if sent:
                c["missed"] = 0
            o = self._out(st["out"].get("canary"))
            if o:
                st["out"]["canary"] = None
                st["out"]["canary_discord"] = None
                if o.get("mailed") and now - o["at"] >= BACK_MIN:
                    back = now - o["at"]
            self._save(st)
        if back is not None:
            self._back("✅ ההתראות מדיסקורד מגיעות שוב", "בדיקת הממסר חזרה מהדיסקורד דרך הטלפון.", now)
        return True

    def _post(self, url, payload):
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "polybot-relay-check"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status

    def _send(self, cid, now):
        """The canary's post, in its own thread: never blocking. An error: said once on the page, no retry storm (the
        next one at its time)."""
        url = os.environ.get("CANARY_WEBHOOK_URL") or ""
        err = None
        try:
            code = self.post(url, {"content": f"🐤 בדיקת ממסר {cid}", "username": USERNAME})
            if code and int(code) >= 300:
                err = f"HTTP {code}"
        except urllib.error.HTTPError as e:
            err = f"HTTP {e.code}"
        except Exception as e:  # (a timeout, no network: its kind only; the URL is a secret)
            err = type(e).__name__
        finally:
            self.sending = False
        with self.lock:
            st = self._state()
            c = st["canary"]
            if err:
                if c.get("pending") == cid:
                    c["pending"] = None  # (not sent: never counted as missed)
                was = c.get("error")
                c["error"], c["error_at"] = err, now
                self._save(st)
                if not was:
                    log.warning("relay canary: the webhook failed (%s)", err)
                    self.a.note("mentor", "🐤 בדיקת הממסר לא נשלחה", f"הדיסקורד החזיר שגיאה ({err}): לבדוק את CANARY_WEBHOOK_URL",
                                "bad", now)
            else:
                c["error"] = None
                self._save(st)

    # ---------- the watch (the mentor's poll, every few seconds) ----------
    def watch(self, now=None):
        now = now or time.time()
        if self.first is None:
            self.first = now
        S = self.a.settings()
        on = self.active(now, S)
        mails = []
        cid = None
        with self.lock:
            st = self._state()
            b, c, out = st["beat"], st["canary"], st["out"]
            changed = False
            judge = on and now - self.first >= GRACE
            # (the heartbeat: judged once the phone has ever beaten; silent HEARTBEAT_MAX: one mail per outage)
            silent = b.get("last") and now - b["last"] >= HEARTBEAT_MAX
            today = dt.datetime.fromtimestamp(now, IL).date().isoformat()
            ob = self._out(out.get("beat"))
            # (1.556, the owner's yes, 11.12.2026: an outage that began past the day's mail cap was never mailed, not even
            #  the next day: 10.12 18:50 to 11.12 17:43 in silence. Not mailed: tried again on a later day of the outage)
            again = bool(ob and not ob.get("mailed") and ob.get("tried") != today)
            if judge and silent and (not ob or again):
                out["beat"], changed = {"at": b["last"], "mailed": True}, True
                mails.append(("📵 הממסר שותק", f"הטלפון לא דיווח {round((now - b['last']) / 60)} דקות: הודעות של המנטור לא מגיעות "
                              "עכשיו. בינתיים אפשר להדביק את ההודעות שלו בתיבה בדף המנטור."))
            # (the canary not back in CANARY_WAIT: missed)
            p = c.get("pending")
            if p and now - ((c.get("sent") or {}).get(p) or now) >= CANARY_WAIT:
                c["pending"], c["missed"], changed = None, (c.get("missed") or 0) + 1, True
                alive = b.get("last") and now - b["last"] < HEARTBEAT_MAX
                oc = self._out(out.get("canary"))
                if judge and (not oc or (not oc.get("mailed") and oc.get("tried") != today)):
                    out["canary"] = {"at": (oc or {}).get("at") or (c.get("sent") or {}).get(p) or now, "mailed": True}
                    mails.append(("🐤 ההתראות מדיסקורד לא מגיעות לממסר",
                                  f"בדיקת הממסר לא חזרה תוך {CANARY_WAIT // 60} דקות"
                                  + (" (הטלפון עצמו כן מדווח)" if alive else "") + f". אולי: {WHY_CANARY}. בינתיים אפשר "
                                  "להדביק את ההודעות שלו בתיבה בדף המנטור."))
                elif judge and c["missed"] >= 2 and alive and not out.get("canary_discord"):
                    out["canary_discord"] = now
                    mails.append(("🐤 הטלפון חי אבל דיסקורד לא מקפיץ התראות",
                                  "שתי בדיקות ממסר ברצף לא חזרו, והטלפון כן מדווח: דיסקורד לא מקפיץ התראות (פתוח על הטלפון? "
                                  "ההתראות של השרת לא על 'כל ההודעות'?). בינתיים אפשר להדביק את ההודעות שלו בתיבה בדף המנטור."))
            # (a canary at its time, inside the hours, with the secret set; never two at once)
            if (on and os.environ.get("CANARY_WEBHOOK_URL") and not c.get("pending") and not self.sending
                    and now - (c.get("last_sent") or 0) >= CANARY_EVERY):
                cid = secrets.token_hex(3)
                sent = {k: v for k, v in (c.get("sent") or {}).items() if now - v < 86400}
                sent[cid] = now
                c.update(sent=sent, last_sent=now, pending=cid)
                self.sending, changed = True, True
            if changed:
                self._save(st)
        for title, text in mails:
            if not self._mail(title, text, now):  # (past the day's cap: not mailed, so no "✅" for it either)
                with self.lock:
                    st = self._state()
                    for k in ("beat", "canary"):
                        o = self._out(st["out"].get(k))
                        if o and o.get("mailed") and title.startswith("📵" if k == "beat" else "🐤 ההתראות"):
                            st["out"][k] = {**o, "mailed": False, "tried": dt.datetime.fromtimestamp(now, IL).date().isoformat()}
                    self._save(st)
        if cid:
            threading.Thread(target=self._send, args=(cid, now), daemon=True, name="relay-canary").start()

    # ---------- the mail and the page ----------
    def _positions(self):
        orders = ((self.a._get("ibkr", {"orders": {}}) or {}).get("orders") or {}).values()
        return [f"{o['symbol']} {'שורט' if o.get('side') == 'short' else 'לונג'} {o.get('filled') or o.get('qty')}"
                for o in orders if o.get("strategy") == "mentor" and o.get("status") == "open"]

    def _mail(self, title, text, now, urgent=True):
        """Into the mentor's mail queue, urgent: at once, quiet hours or the mentor's mails off (as "❓ לא הובן"). At most
        MAIL_CAP a day (Israel's), the count kept; past it the page only, and one note. True when queued."""
        day = dt.datetime.fromtimestamp(now, IL).date().isoformat()
        with self.lock:
            st = self._state()
            n = st.get("mails") if (st.get("mails") or {}).get("day") == day else {"day": day, "n": 0}
            if n["n"] >= MAIL_CAP:
                first = not n.get("capped")
                n["capped"] = True
                st["mails"] = n
                self._save(st)
                if first:
                    try:
                        self.a.note("mentor", "📱 הממסר: הגיע לתקרת המיילים היום",
                                    f"{MAIL_CAP} מיילים של הממסר היום: השאר רק בדף ({title})", "bad", now)
                    except Exception:
                        pass
                return False
            n["n"] += 1
            st["mails"] = n
            fold = [x["text"] for x in (st.get("fold") or []) if now - x["ts"] < 86400]
            st["fold"] = []
            self._save(st)
        pos = self._positions()
        body = text + ("\n\nהפוזיציות הפתוחות של המנטור: " + ", ".join(pos) if pos else "\n\nאין פוזיציות פתוחות של המנטור.")
        if fold:
            body += "\n\nבינתיים (מחוץ לשעות): " + " · ".join(fold)
        try:
            with self.a.mentor_mail_lock:
                q = self.a._get("mentor_mails", []) or []
                q.append({"ts": now, "text": body, "author": None, "symbol": None, "status": "relay", "what": title,
                          "why": None, "id": None, "relay": title, "urgent": urgent})
                self.a._set("mentor_mails", q[-50:])
        except Exception as e:
            log.warning("relay mail: %s", e)
        try:
            self.a.note("mentor", title, text, "bad" if not title.startswith("✅") else "good", now)
        except Exception:
            pass
        return True

    def view(self, now=None):
        now = now or time.time()
        st = self._state()
        b, c = st["beat"], st["canary"]
        S = self.a.settings()
        return {**self.inbox_view(now),
                "beat": b.get("last"), "battery": b.get("battery"), "beats_today": b.get("today"),
                "last_discord": b.get("last_discord"), "silent": bool(st["out"].get("beat")),
                "canary_on": bool(os.environ.get("CANARY_WEBHOOK_URL")), "canary_back": c.get("last_back"),
                "canary_sent": c.get("last_sent"), "delay": c.get("delay"), "missed": c.get("missed") or 0,
                "canary_out": bool(st["out"].get("canary")), "error": c.get("error"), "active": self.active(now, S),
                "watch_on": S.get("relay_watch_on", True), "from": S.get("relay_from") or "07:00",
                "to": S.get("relay_to") or "24:00", "sat": bool(S.get("relay_sat")), "now": now,
                "mails_today": (st.get("mails") or {}).get("n", 0) if (st.get("mails") or {}).get("day") == dt.datetime.fromtimestamp(now, IL).date().isoformat() else 0,
                "capped": bool((st.get("mails") or {}).get("capped")) and (st.get("mails") or {}).get("day") == dt.datetime.fromtimestamp(now, IL).date().isoformat()}
