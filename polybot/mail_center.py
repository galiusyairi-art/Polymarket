"""(1.573) All the mails, in one place (the owner, 14.12.2026: "a lot of what we once did is gone: reset the mails, the
sending and the settings. I want only: a mail when the mentor's trade comes in, with his quote under it and the trade's
details; one summary, every day at 22:15 Vienna (my own account, the mentor's, Deribit, FairBot); a mail every time we
enter a position in Deribit").

So the notifier's old mails (Polymarket's main strategy, its lab, its daily summary, Atlas's own trades and summaries, the
mentor's messages and videos, the research's cost, AI scans) are no longer sent: what they queue is taken and marked
handled, never mailed later in a flood. Every send goes through Notifier.send, which drops a mail not sent inside
`notifier.allow(kind)`: only this module (and the owner's own buttons: a test, "send again", "send the summary now")
opens that door. One more kind, off unless the owner turns it on: urgent alerts (a mentor's message waiting for the
owner's decision, IBKR failures, the server stuck, Neon's kill switch).
"""
import datetime as dt
import html
import json
import logging
import re
import threading
import time
from zoneinfo import ZoneInfo

from .notify import ACCENT, BAD, GOOD, LINE, MUTED, TEXT, _iso, _ltr, _money

log = logging.getLogger("polybot.mail_center")

VIENNA = ZoneInfo("Europe/Vienna")
KEY = "mail_center"
DEFAULTS = {"mentor_entry": True, "mentor_msgs": True, "deribit_entry": True, "daily": True, "daily_time": "22:15",
            "alerts": False, "atlas_entry": True}
LIVE_WAIT = 2 * 3600  # seconds the summary waits for a fresh reading of the IBKR account after its time
RETRY_AFTER = 600  # seconds before a mail that failed is tried again
COIN = {"BTC": "ביטקוין", "ETH": "את'ריום", "SOL": "סולנה"}


def shell(title, body, url, preheader=""):
    hidden = (f'<div style="display:none;max-height:0;overflow:hidden;opacity:0">{html.escape(preheader)}'
              f'{"&#847;&zwnj;&nbsp;" * 40}</div>' if preheader else "")
    link = (f'<p style="margin:24px 0 0"><a href="{html.escape(url)}" style="background:{ACCENT};color:#fff;'
            f'padding:10px 18px;border-radius:8px;text-decoration:none;font-weight:600">פתח את הדשבורד</a></p>' if url else "")
    return f"""<!doctype html><html lang="he" dir="rtl"><body style="margin:0;background:#f6f7f9;
font-family:Arial,Helvetica,sans-serif;color:{TEXT}">{hidden}<div dir="rtl" style="max-width:600px;margin:0 auto;padding:20px">
<div style="font-size:13px;color:{MUTED};margin-bottom:6px">📬 Polybot</div>
<h1 style="font-size:20px;margin:0 0 16px">{title}</h1>{body}{link}
<p style="font-size:12px;color:{MUTED};margin-top:28px">את המיילים מגדירים במקום אחד: הגדרות ← התראות במייל.</p>
</div></body></html>"""


def _signed(x):
    if x is None:
        return "–"
    return f'<b style="color:{GOOD if x >= 0 else BAD}">{_ltr(_money(x, signed=True))}</b>'


def _left(seconds):
    """Time left, in words: "2 ימים 5 שע'", "3 שע' 10 דק'", "הוכרע"."""
    if seconds is None:
        return "–"
    if seconds <= 0:
        return "הגיע מועד ההכרעה"
    d, rem = divmod(int(seconds), 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d} {'יום' if d == 1 else 'ימים'} {h} שע'"
    if h:
        return f"{h} שע' {m} דק'"
    return f"{m} דק'"


def _box(inner, border=LINE):
    return f'<div style="background:#fff;border:1px solid {border};border-radius:14px;padding:16px;margin:0 0 12px">{inner}</div>'


def _tiles(items):
    """Cards, two by two (tables: what every mail program lays out)."""
    cells = [f'<td width="50%" valign="top" style="padding:5px"><div style="background:#fff;border:1px solid {LINE};border-radius:12px;'
             f'padding:12px;text-align:center"><div style="font-size:12px;color:{MUTED}">{label}</div>'
             f'<div style="font-size:24px;font-weight:800;margin:4px 0 2px">{big}</div>'
             f'<div style="font-size:12px;color:{MUTED}">{sub}</div></div></td>' for label, big, sub in items]
    rows = "".join("<tr>" + "".join(cells[i:i + 2]) + "</tr>" for i in range(0, len(cells), 2))
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{rows}</table>'


def _h2(text):
    return f'<h2 style="font-size:18px;margin:30px 0 8px;padding-top:16px;border-top:2px solid {LINE}">{text}</h2>'


class MailCenter:
    def __init__(self, notifier):
        self.n = notifier
        self._lock = threading.Lock()
        self._retry = {}  # kind -> not before (a mail that failed)
        self.last = {}  # kind -> {"ts", "ok", "what"}

    # ---------- settings ----------
    def settings(self):
        try:
            stored = json.loads(self.n.store.get_setting(KEY) or "{}") or {}
        except (TypeError, ValueError):
            stored = {}
        return {**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS}}

    def update(self, changes):
        s = self.settings()
        for k, v in (changes or {}).items():
            if k not in DEFAULTS:
                continue
            if isinstance(DEFAULTS[k], bool):
                s[k] = bool(v)
            else:
                if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(v)):
                    raise ValueError("שעה לא תקינה (למשל 22:15)")
                s[k] = str(v)
        self.n.store.set_setting(KEY, json.dumps(s))
        return s

    def status(self):
        return dict(self.settings(), last=self.last, daily_day=self.n.store.get_setting("mail_center_daily_day"))

    # ---------- the loop (the notifier's, every few seconds) ----------
    def tick(self, now, can):
        s = self.settings()
        # Polymarket's main strategy: its trades never mailed (marked handled, so nothing floods if the old mails come back)
        self.n.store._x("UPDATE bets INDEXED BY bets_unnotified SET notified = 3 WHERE notified != 3")
        for k in ("notify_lab_pending", "notify_cand_pending", "notify_rr_pending"):
            if (self.n.store.get_setting(k) or "[]") != "[]":
                self.n.store.set_setting(k, "[]")
        with self.n.allow("alert" if s["alerts"] else None):
            self.n._watch_problems(now, s["alerts"] and can)
        for step in (self._atlas, self._deribit, self._daily):
            try:
                step(now, can, s)
            except Exception as e:
                self.n.last_error = f"{time.strftime('%H:%M')} {step.__name__}: {type(e).__name__}: {e}"
                log.exception("mail center: %s", step.__name__)

    def _due(self, kind, now):
        return now >= self._retry.get(kind, 0.0)

    def _send(self, kind, what, fn, now):
        """Run one mail inside the door for its kind: (sent, why not)."""
        with self.n.allow(kind):
            ok, why = self.n._attempt(fn, kind)
        self.last[kind] = {"ts": now, "ok": ok, "what": what, "why": why}
        if not ok:
            self._retry[kind] = now + RETRY_AFTER
        return ok, why

    # ---------- the mentor: his messages, his videos ----------
    def _mentor_msgs(self, now, can, s, A, atlas):
        """(1.574, the owner 14.12.2026: "the mentor's messages and videos I do need, as a summary") his messages, each as
        he wrote it with what the system did (atlas_mail's own mail: a burst together; one that opened a position rides
        the entry's mail); a message that only links videos waits for its video's mail, which carries its words."""
        from .mentor_video import MAILS, video_ids
        lock = getattr(atlas, "mentor_mail_lock", None) or threading.Lock()
        with lock:
            q = atlas._get("mentor_mails", []) or []
            keep = [m for m in q if m.get("choices") or m.get("urgent") or m.get("relay") or not video_ids(m.get("text") or "")]
            if len(keep) != len(q):
                atlas._set("mentor_mails", keep)
        on = s["mentor_msgs"]
        sA = {**A.settings(), "quiet_live": False, "mentor_msgs": on, "open_live": s["mentor_entry"], "close_live": False}
        door = "mentor_msgs" if on else ("alert" if s["alerts"] else None)
        with self.n.allow(door):
            A._tick_mentor(now, can, sA)
        vq = atlas._get(MAILS) or []
        if not vq:
            return
        atlas._set(MAILS, [])
        if not (on and can):
            return
        failed = [v for v in vq if v.get("failed")]
        for v in [v for v in vq if not v.get("failed")]:
            ok, _ = self._send("mentor_msgs", "סרטון " + str(v.get("id")), lambda v=v: self.n.send(*self.video_mail(v)), now)
            if not ok:
                atlas._set(MAILS, (atlas._get(MAILS) or []) + [v])
        if failed:
            ok, _ = self._send("mentor_msgs", "סרטון שלא נקרא", lambda: self.n.send(*self.video_failed_mail(failed)), now)
            if not ok:
                atlas._set(MAILS, (atlas._get(MAILS) or []) + failed)

    @staticmethod
    def _his_words(note):
        """His message's own words, without the links and the @everyone."""
        t = re.sub(r"https?://\S+|@everyone|@here", "", note or "")
        return re.sub(r"\n{3,}", "\n\n", t).strip()

    def video_mail(self, v):
        """One video of his, summed up (the owner, 14.12.2026): a few sentences of what he thinks of the market, then the
        assets he named in a table: the side, the price or entry point, what must happen, until when, and the minute in
        the video. INFORMATION only: nothing of it reaches an order."""
        from .mentor_video import NAMES
        esc = html.escape
        link = f"https://youtu.be/{v['id']}"
        when = dt.datetime.fromtimestamp(v.get("ts") or time.time(), VIENNA).strftime("%d.%m %H:%M")
        words = self._his_words(v.get("note"))
        th = f'style="padding:6px 4px;font-size:11px;color:{MUTED};font-weight:600;text-align:right;border-bottom:1px solid {LINE}"'
        td = f'style="padding:8px 4px;border-top:1px solid {LINE};vertical-align:top"'
        DIR = {"long": ("⬆️ לונג", GOOD), "short": ("⬇️ שורט", BAD)}
        rows = []
        for it in v.get("items") or []:
            d, col = DIR.get(it.get("direction"), ("–", MUTED))
            lv = it.get("level")
            price = "–" if lv is None else _ltr(f"{lv:,.10g}")
            if lv is not None and it.get("flag") == "suspect":
                price += f'<br><span style="font-size:11px;color:{BAD}">רחוק מהמחיר עכשיו: אולי נשמע לא נכון</span>'
            t = int(it.get("t") or 0)
            until = dt.datetime.fromtimestamp(it["until"], VIENNA).strftime("%d.%m") if it.get("until") else "–"
            asset = it.get("asset") or ""
            rows.append(f'<tr><td {td}><b>{esc(NAMES.get(asset, asset))}</b></td><td {td}><span style="color:{col};font-weight:700">{d}</span></td>'
                        f'<td {td}>{price}</td><td {td}>{esc(it.get("condition") or "")}'
                        f'<div style="font-size:11px;color:{MUTED};margin-top:3px">"{esc(it.get("quote") or "")}"</div></td>'
                        f'<td {td}>{until}</td><td {td}><a href="{esc(link, quote=True)}&t={t}" style="color:{ACCENT}">▶ {t // 60}:{t % 60:02d}</a></td></tr>')
        table = (f'<table width="100%" cellpadding="0" cellspacing="0" style="font-size:13px;border-collapse:collapse">'
                 f'<tr><th {th}>נכס</th><th {th}>כיוון</th><th {th}>מחיר / כניסה</th><th {th}>מה צריך לקרות</th><th {th}>עד</th><th {th}>בסרטון</th></tr>'
                 f'{"".join(rows)}</table>' if rows else
                 f'<p style="color:{MUTED};font-size:14px">לא נמצאו בסרטון מחירים או תוכניות שאפשר לאמת מהמילים שלו.</p>')
        body = (f'<div style="font-size:13px;color:{MUTED};margin-bottom:10px">{when} (שעון וינה) · <a href="{esc(link, quote=True)}" style="color:{ACCENT}">{esc(link)}</a></div>'
                + (_box(f'<div style="font-size:13px;font-weight:700;margin-bottom:6px">💬 מה הוא כתב בדיסקורד</div>'
                        f'<div dir="auto" style="white-space:pre-wrap;font-size:14px;line-height:1.6">{esc(words)}</div>') if words else "")
                + _box(f'<div style="font-size:13px;font-weight:700;margin-bottom:6px">🧭 מה הוא חושב על השוק</div>'
                       f'<div style="font-size:15px;line-height:1.7">{esc(v.get("summary") or "–")}</div>')
                + f'<h2 style="font-size:16px;margin:18px 0 8px">📋 מניות ונכסים שהוא הזכיר</h2>' + table
                + f'<p style="font-size:12px;color:{MUTED}">מידע בלבד: שום דבר מזה לא נכנס לפקודות. כל שורה נבדקה מול התמלול: הציטוט מופיע בו מילה במילה, '
                  f'והמחיר הוא מספר שהוא אמר. מחיר שהוא רק הצביע עליו בגרף לא מופיע.</p>')
        first = re.sub(r"\s+", " ", v.get("summary") or "")[:70]
        return f"🎬 רז: סיכום הסרטון · {first}", shell("🎬 רז: סיכום הסרטון", body, self.n.url, first)

    def video_failed_mail(self, vs):
        """His video(s) whose transcript couldn't be read (YouTube refused the server, or no captions): his words and the
        links, and how to have it summed up (the transcript pasted on the mentor's tab)."""
        esc = html.escape
        words = next((self._his_words(v.get("note")) for v in vs if self._his_words(v.get("note"))), "")
        links = "".join(f'<li><a href="https://youtu.be/{esc(v["id"])}" style="color:{ACCENT}">https://youtu.be/{esc(v["id"])}</a>'
                        f' · {esc(v.get("why") or "התמליל לא נקרא")}</li>' for v in vs)
        body = ((_box(f'<div style="font-size:13px;font-weight:700;margin-bottom:6px">💬 מה הוא כתב בדיסקורד</div>'
                      f'<div dir="auto" style="white-space:pre-wrap;font-size:14px;line-height:1.6">{esc(words)}</div>') if words else "")
                + f'<ul style="font-size:14px;line-height:1.8">{links}</ul>'
                + f'<p style="font-size:14px">אין עדיין סיכום: לא הצלחתי לקרוא את התמליל. כדי לקבל אותו, אפשר להעתיק את התמליל מיוטיוב '
                  f'("הצגת תמליל" מתחת לסרטון) ולהדביק אותו באטלס ← המנטור ← הסרטונים. הסיכום יגיע במייל כמה דקות אחרי.</p>')
        return (f"🎬 רז העלה {'סרטון' if len(vs) == 1 else f'{len(vs)} סרטונים'}: התמליל לא נקרא",
                shell("🎬 רז העלה סרטון", body, self.n.url, "התמליל לא נקרא: אפשר להדביק אותו"))

    # ---------- Atlas: only the mentor's entries ----------
    def _atlas(self, now, can, s):
        A = self.n.atlas_mail
        if A is None:
            return
        atlas = A.atlas
        alerts = atlas._get("alert_mails", []) or []
        if alerts:
            atlas._set("alert_mails", [])
            if s["alerts"] and can:
                self._send("alert", "תקלה באינטראקטיב", lambda: A.mail_alerts(alerts), now)
        if atlas._get("cost_mails"):
            atlas._set("cost_mails", [])
        self._mentor_msgs(now, can, s, A, atlas)
        if not (self._due("mentor_entry", now) and self._due("atlas_entry", now)):
            return
        q = atlas.peek_mails()
        if not q:
            return
        sent_any = False
        for kind in ("open", "close"):
            for mode in ("sim", "live"):
                rows = [m["trade"] for m in atlas.take_mails(kind, mode)]
                if not rows:
                    continue
                his = [t for t in rows if kind == "open" and mode == "live" and t.get("strategy") == "mentor"]
                # (1.587, the owner 16.12.2026: "if my automatic bot enters a position I want a mail at once, only once it
                #  is in": Atlas's own strategies' real-money entries, at the fill; never a manual or a test order)
                own = [t for t in rows if kind == "open" and mode == "live" and t.get("strategy") not in ("mentor", "test")
                       and not t.get("manual")]
                others = [t for t in rows if t not in his and t not in own]
                if others:
                    atlas.record_mail(others, kind, False, "כבוי: נשלחים רק מיילי כניסה בכסף אמיתי (המנטור, הבוט האוטומטי)")
                for t in own:
                    if not (s["atlas_entry"] and can):
                        atlas.record_mail([t], kind, False, "מייל הכניסה של הבוט האוטומטי כבוי" if can else "המייל לא מוגדר")
                        continue
                    ok, why = self._send("atlas_entry", t["symbol"], lambda t=t: A.mail_opened([t], "live"), now)
                    atlas.record_mail([t], kind, ok, why)
                    if not ok:  # (back in the queue: tried again in RETRY_AFTER)
                        atlas.queue_mails("live", [t], [], now)
                    sent_any = sent_any or ok
                for t in his:
                    if not (s["mentor_entry"] and can):
                        atlas.record_mail([t], kind, False, "מייל הכניסה של המנטור כבוי" if can else "המייל לא מוגדר")
                        continue
                    ok, why = self._send("mentor_entry", t["symbol"], lambda t=t: A.mail_opened([t], "live"), now)
                    atlas.record_mail([t], kind, ok, why)
                    if not ok:  # (back in the queue: tried again in RETRY_AFTER)
                        atlas.queue_mails("live", [t], [], now)
                    sent_any = sent_any or ok
        return sent_any

    # ---------- Deribit: each position entered ----------
    def _deribit(self, now, can, s):
        D = getattr(getattr(self.n.engine, "papertests", None), "deribit", None)
        if D is None:
            return
        last = self.n.store.get_setting("mail_center_drb_last")
        top = (D._read("SELECT COALESCE(MAX(id), 0) FROM drb_live") or [(0,)])[0][0]
        if last is None:  # (the first time: from now on, never the positions entered before)
            self.n.store.set_setting("mail_center_drb_last", str(top))
            return
        last = int(float(last))
        if top <= last or not self._due("deribit_entry", now):
            return
        rows = D._read("SELECT id, ts, cur, strike, expiry, side, price, model, gap, shares, paid, status FROM drb_live "
                       "WHERE id > ? ORDER BY id", (last,))
        for r in rows:
            if r[11] == "filled" and s["deribit_entry"] and can:
                ok, _ = self._send("deribit_entry", f"{r[2]} {r[3]:g}", lambda r=r: self.n.send(*self.deribit_mail(r, D, now)), now)
                if not ok:
                    return  # (this one again in RETRY_AFTER; the ones after it wait behind it)
            self.n.store.set_setting("mail_center_drb_last", str(r[0]))

    def deribit_mail(self, r, D, now):
        i, ts, cur, strike, expiry, side, price, model, gap, shares, paid, _ = r
        coin = COIN.get(cur, cur)
        what = f"{coin} מעל {_money(strike, 0)}"
        yes = side == "yes"
        bet = "כן (יהיה מעל)" if yes else "לא (לא יהיה מעל)"
        chance = model if yes else (None if model is None else 1 - model)
        win = (shares or 0) - (paid or 0)
        when = dt.datetime.fromtimestamp(expiry, VIENNA).strftime("%d.%m %H:%M")
        try:
            S = D.settings()
            used = max(0.0, -D.realised()) + D.open_cost()
            budget = f"{_ltr(_money(used))} מתוך {_ltr(_money(S['budget'], 0))}"
        except Exception:
            budget = "–"
        body = _box(
            f'<div style="font-size:26px;font-weight:800">🐸 {html.escape(what)}</div>'
            f'<div style="font-size:15px;margin-top:4px">הימור: <b>{bet}</b> · מוכרע ב-{when} (שעון וינה) · עוד {_left(expiry - now)}</div>')
        body += _tiles([
            ("💲 שילמנו", _ltr(_money(paid)), f"{shares or 0:g} מניות ב-{price * 100:.0f}¢"),
            ("🎯 אם ננצח", _ltr(_money(win, signed=True)), f"מקבלים {_ltr(_money(shares))}"),
            ("📉 אם נפסיד", _ltr(_money(-(paid or 0), signed=True)), "כל מה ששילמנו"),
            ("🧮 הסיכוי לפי דרביט", "–" if chance is None else f"{chance * 100:.0f}%",
             f"המחיר {price * 100:.0f}¢ · פער {(gap or 0) * 100:.1f}¢"),
        ])
        body += f'<p style="font-size:13px;color:{MUTED}">תקציב הפיילוט בשימוש: {budget} (הפסד שמומש + פתוחות).</p>'
        subject = f"🐸 דרביט: נכנסה פוזיציה · {what} · {'כן' if yes else 'לא'} · {_iso(_money(paid))}"
        return subject, shell("נכנסה פוזיציה בדרביט", body, self.n.url, f"{bet} · {_money(paid)} · אם ננצח {_money(win, signed=True)}")

    # ---------- the daily summary, 22:15 Vienna ----------
    def _day(self, now, s):
        local = dt.datetime.fromtimestamp(now, VIENNA)
        hh, mm = (int(x) for x in s["daily_time"].split(":"))
        due = local.date() if (local.hour, local.minute) >= (hh, mm) else local.date() - dt.timedelta(days=1)
        at = dt.datetime.combine(due, dt.time(hh, mm), VIENNA).timestamp()
        return due.isoformat(), at

    def _daily(self, now, can, s):
        if not (s["daily"] and can) or not self._due("daily", now):
            return
        day, at = self._day(now, s)
        done = self.n.store.get_setting("mail_center_daily_day")
        if done is None:  # (the first time: from today on)
            local = dt.datetime.fromtimestamp(now, VIENNA)
            if day != local.date().isoformat():
                self.n.store.set_setting("mail_center_daily_day", day)
                return
        elif done >= day:
            return
        if now - at > 20 * 3600:  # (a day missed while the server was down: not sent the next afternoon)
            self.n.store.set_setting("mail_center_daily_day", day)
            return
        A = self.n.atlas_mail
        L = A.atlas.live_book(now) if A is not None else None
        if L and (L.get("never") or not L.get("connected")) and now < at + LIVE_WAIT:
            return  # (waits for a fresh reading of the account, LIVE_WAIT at most)
        ok, _ = self._send("daily", day, lambda: self.n.send(*self.daily_mail(now, L)), now)
        if ok:
            self.n.store.set_setting("mail_center_daily_day", day)

    def send_daily_now(self):
        if not (self.n.configured() and self.n.settings()["email"]):
            raise ValueError("אין כתובת מייל או ששרת המייל לא מוגדר")
        A = self.n.atlas_mail
        now = time.time()
        with self.n.allow("manual"):
            self.n.send(*self.daily_mail(now, A.atlas.live_book(now) if A is not None else None))

    def daily_mail(self, now, L=None):
        parts, pre = [], []
        for name, fn in (("ibkr", self._part_ibkr), ("deribit", self._part_deribit), ("fairbot", self._part_fairbot)):
            try:
                html_, line = fn(now, L)
            except Exception as e:
                log.exception("daily summary: %s", name)
                html_, line = f'<p style="color:{BAD}">לא הצלחתי לקרוא את החלק הזה: {html.escape(type(e).__name__)}: {html.escape(str(e))[:200]}</p>', None
            parts.append(html_)
            if line:
                pre.append(line)
        date = dt.datetime.fromtimestamp(now, VIENNA).strftime("%d.%m")
        return (f"📊 הסיכום היומי · {date}" + (f" · {pre[0]}" if pre else ""),
                shell(f"הסיכום היומי · {date}", "".join(parts), self.n.url, " · ".join(pre)))

    def _part_ibkr(self, now, L):
        A = self.n.atlas_mail
        if A is None or not L:
            body = (_h2("🙋 החשבון הידני שלי") + f'<p style="color:{MUTED}">אין קריאה של החשבון באינטראקטיב: אטלס לא מחובר במסחר בכסף אמיתי.</p>'
                    + _h2("🎓 המנטור") + f'<p style="color:{MUTED}">אין קריאה של החשבון באינטראקטיב.</p>')
            return body, None
        if L.get("never"):
            err = f" ({html.escape(L['error'])})" if L.get("error") else ""
            return (_h2("🙋 החשבון הידני שלי") + f'<p style="color:{BAD}">IB Gateway לא ענה{err}: אין עדיין קריאה של החשבון.</p>'), None
        stale = "" if L.get("connected") else f'<p style="color:{BAD};font-size:13px">⚠️ אין חיבור לאינטראקטיב כרגע: המספרים מהקריאה האחרונה.</p>'
        M = L.get("manual") or {}
        pos = M.get("positions") or []
        head = (f'<p style="font-size:13px;color:{MUTED};margin:0 0 8px">החשבון כולו {_ltr(_money(L.get("value")))} · מזומן {_ltr(_money(L.get("cash")))}'
                f' · היום בכל החשבון {_signed(L.get("today"))}</p>')
        mine = _tiles([
            ("📅 P&amp;L היום", _signed(M.get("today")), "לפי המחיר מאתמול" + ("" if M.get("today_known", True) else " (לא לכל המניות יש מחיר)")),
            ("💰 P&amp;L פתוח", _signed(M.get("open_pnl")), f"{len(pos)} פוזיציות · שווי {_ltr(_money(M.get('value')))}"),
        ])
        body = _h2("🙋 החשבון הידני שלי") + stale + head + mine + A._live_tables({"positions": pos, "closed": []})
        Mn = L.get("mentor") or {}
        body += _h2("🎓 המנטור")
        if Mn.get("positions") or Mn.get("closed") or Mn.get("entered") or Mn.get("trades"):
            body += A._live_cards(Mn) + A._live_tables(Mn)
        else:
            body += f'<p style="color:{MUTED}">אין למנטור פוזיציות פתוחות, ולא נסגר טרייד שלו היום.</p>'
        line = f"ידני היום {_money(M.get('today'), signed=True)}" if M.get("today") is not None else None
        return body, line

    def _part_deribit(self, now, L):
        D = getattr(getattr(self.n.engine, "papertests", None), "deribit", None)
        if D is None:
            return _h2("🐸 דרביט") + f'<p style="color:{MUTED}">הפיילוט לא רץ.</p>', None
        V = D.view(now)
        S, Sm, st = V["settings"], V["summary"], V.get("open") or []
        local_day = dt.datetime.fromtimestamp(now, VIENNA).date()
        opened_today = sum(1 for o in (V.get("orders") or []) if o["status"] == "filled"
                           and dt.datetime.fromtimestamp(o["ts"], VIENNA).date() == local_day)
        rows, cur_pnl, sell_pnl, max_win, priced = [], 0.0, 0.0, 0.0, 0
        th = f'style="padding:6px 4px;font-size:11px;color:{MUTED};font-weight:600;text-align:right;border-bottom:1px solid {LINE}"'
        td = f'style="padding:8px 4px;border-top:1px solid {LINE};vertical-align:top"'
        for o in sorted(st, key=lambda o: o["expiry"]):
            m, dcd = o.get("mark") or {}, o.get("decided")
            win = (o["shares"] or 0) - (o["paid"] or 0)
            max_win += win
            if dcd:
                now_pnl, note = dcd["pnl"], ("✅ ניצחה (לפי הנר)" if dcd["won"] else "❌ הפסידה (לפי הנר)") + ", ממתין לתשלום"
                cur_pnl += dcd["pnl"]
                sell_pnl += dcd["pnl"]
                priced += 1
            else:
                now_pnl, note = m.get("pnl"), _left(o["expiry"] - now)
                if m.get("pnl") is not None:
                    cur_pnl += m["pnl"]
                    priced += 1
                sell_pnl += m.get("sell_now") if m.get("sell_now") is not None else (m.get("pnl") or 0.0)
            what = f"{COIN.get(o['cur'], o['cur'])} מעל {_money(o['strike'], 0)} · {'כן' if o['side'] == 'yes' else 'לא'}"
            rows.append(f'<tr><td {td}><b>{html.escape(what)}</b><br><span style="font-size:11px;color:{MUTED}">'
                        f'{dt.datetime.fromtimestamp(o["expiry"], VIENNA):%d.%m %H:%M} · שילמנו {_ltr(_money(o["paid"]))}</span></td>'
                        f'<td {td}>{note}</td><td {td}>{_signed(now_pnl)}'
                        + (f'<br><span style="font-size:11px;color:{MUTED}">מכירה עכשיו {_ltr(_money(m["sell_now"], signed=True))}</span>'
                           if not dcd and m.get("sell_now") is not None else "")
                        + f'</td><td {td}>{_ltr(_money(win, signed=True))}</td></tr>')
        table = (f'<table width="100%" cellpadding="0" cellspacing="0" style="font-size:13px;border-collapse:collapse">'
                 f'<tr><th {th}>פוזיציה</th><th {th}>זמן שנשאר</th><th {th}>רווח עכשיו</th><th {th}>אם תנצח</th></tr>{"".join(rows)}</table>'
                 if rows else f'<p style="color:{MUTED};font-size:14px">אין פוזיציות פתוחות.</p>')
        state = ("🟢 פעיל בכסף אמיתי" if S.get("live") else "⚪ כבוי" + (f": {html.escape(S['off_why'])}" if S.get("off_why") else ""))
        body = _h2("🐸 דרביט") + f'<p style="font-size:13px;color:{MUTED};margin:0 0 8px">{state} · ${S["stake"]:g} לכל אות · תקציב ${S["budget"]:g}' \
            f' (בשימוש {_ltr(_money(Sm.get("budget_used")))}) · בארנק {_ltr(_money(V.get("cash")))}</p>'
        body += _tiles([
            ("💰 רווח כולל מההתחלה", _signed(Sm.get("realised")), f"{Sm.get('settled') or 0} הוכרעו או נמכרו · {Sm.get('wins') or 0} ניצחו"),
            ("📂 פוזיציות", f"{len(st)} פתוחות", f"{Sm.get('filled') or 0} נפתחו מההתחלה · {opened_today} היום"),
            ("📈 הפתוחות עכשיו", _signed(cur_pnl if priced else None), f"במחיר השוק · אם נמכור עכשיו {_ltr(_money(sell_pnl, signed=True))}" if st else "אין פתוחות"),
            ("🎯 אם כל הפתוחות ינצחו", _signed(max_win if st else None), "הרווח המקסימלי שעוד יכול להיכנס" if st else "–"),
        ])
        body += table
        line = f"דרביט {_money(Sm.get('realised'), signed=True)} מההתחלה"
        return body, line

    def _part_fairbot(self, now, L):
        F = getattr(self.n.engine, "fairbot", None)
        if F is None:
            return _h2("🤖 FairBot") + f'<p style="color:{MUTED}">FairBot לא רץ.</p>', None
        X = F.state(now)
        mode = "נייר (סימולציה)" if X.get("mode") == "paper" else "כסף אמיתי"
        G = X.get("gate") or {}
        LE = X.get("live_equiv") or {}
        names = {"days": "ימים", "round_trips": "סבבים סגורים", "pnl_pct": "רווח %", "dd_days": "ימי ירידה"}
        checks = " · ".join(f"{'✅' if c.get('ok') else '⏳'} {names.get(c.get('k'), c.get('k'))} {c.get('v')}" for c in G.get("checks") or [])
        verdict = {"go": "✅ עבר", "no": "❌ נכשל", "collecting": "⏳ אוסף נתונים", "waiting": "⏳ ממתין"}.get(G.get("verdict"), G.get("verdict") or "–")
        mk = (X.get("markouts") or {})
        mk_line = " · ".join(f"{k}: {v.get('mean_1h'):+.2f}¢ אחרי שעה" for k, v in mk.items()
                             if k.startswith("Maker") and v.get("mean_1h") is not None)
        T = X.get("today") or {}
        body = _h2("🤖 FairBot") + f'<p style="font-size:13px;color:{MUTED};margin:0 0 8px">{mode}' \
            + (" · 🛑 מתג העצירה דלוק" if X.get("kill_switch") else "") + f' · {X.get("active_markets") or 0} שווקים פעילים</p>'
        body += _tiles([
            ("📅 היום", _signed(T.get("pnl")), f"ממומש {_ltr(_money(T.get('realized'), signed=True))}"),
            ("💰 כולל", _signed(X.get("total_pnl")), f"הון {_ltr(_money(X.get('equity')))}"),
            ("🎯 עסקאות שנסגרו", f"{X.get('closed') or 0}", f"{(X.get('win_rate') or 0) * 100:.0f}% ברווח" if X.get("win_rate") is not None else "–"),
            ("🧪 כמו בכסף אמיתי", _signed(LE.get("pnl")) if LE else "–", f"היום {_ltr(_money(LE.get('today'), signed=True))}" if LE else "–"),
        ])
        body += (f'<p style="font-size:13px;margin:8px 0 0"><b>שער המעבר:</b> {verdict}{" · " + checks if checks else ""}</p>'
                 + (f'<p style="font-size:13px;color:{MUTED};margin:4px 0 0">markout של המייקר: {mk_line}</p>' if mk_line else ""))
        return body, f"FairBot היום {_money(T.get('pnl'), signed=True)}" if T.get("pnl") is not None else None
