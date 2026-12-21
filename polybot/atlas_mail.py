"""Atlas's mails: the same as Polymarket's (notify.py), for the stocks bot's trades.

- A mail when trades open (each with its card: the price, the stop, the target, what a win pays and what
  the stop costs, and the last two months' chart) and when they close (the result, large, in green or
  red, confetti on a win), each kind on its own, the simulation's and real money's apart.
- Every N trades of a kind, or every one; trades of one refresh go out together.
- Quiet hours: nothing is sent, and one mail with everything when they end.
- A daily summary after New York's close: the account, today, this week and month, the day's trades, the
  open ones, the market and what the brain learned.
The address and the mail server are Polymarket's (one owner, one inbox); the choices are Atlas's own.
"""

import datetime as dt
import html
import io
import re
import logging
import threading
import time
from zoneinfo import ZoneInfo

from . import equity
from .notify import BAD, GOOD, LINE, MUTED, ACCENT, _iso, _ltr, _money, confetti_gif

log = logging.getLogger("polybot.atlas_mail")

# Each mode its own (the owner, 28.10.2026: a tab for real money and one for the simulation): the trade mails,
# the daily summary and the quiet hours; the simulation's keys plain, real money's with "_live".
DEFAULTS = {"open": True, "close": True, "open_every": 1, "close_every": 1,
            "open_live": True, "close_live": True, "open_every_live": 1, "close_every_live": 1,
            "daily": True, "daily_time": "23:30", "daily_live": True, "daily_time_live": "23:30",
            "quiet": False, "quiet_from": "02:00", "quiet_to": "10:00",
            "quiet_live": False, "quiet_from_live": "02:00", "quiet_to_live": "10:00",
            "mentor_msgs": True}  # (every message of the mentor's, as he wrote it: the owner, 02.11.2026)
SHARED_ONCE = ("daily", "daily_time", "quiet", "quiet_from", "quiet_to")  # (real money's start as the simulation's were)
MODES = (("sim", ""), ("live", "_live"))
QUIET_SECONDS = 30  # trades of one kind wait this long for more before their mail goes
WHY = {"target": "🎯 יעד", "stop": "🛑 סטופ", "trail": "📈 סטופ נגרר", "breakeven": "↔️ נקודת הכניסה", "time": "⏱ זמן",
       "open": "עדיין פתוח", "manual": "✋ ידני", "test": "🧪 בדיקה", "mentor": "🎓 המנטור יצא"}


def _real(mode):
    return " · כסף אמיתי" if mode == "live" else ""


def _pct(x, signed=False):
    return "–" if x is None else f"{x * 100:+.1f}%" if signed else f"{x * 100:.1f}%"


def shell(title, body, url, preheader=""):
    hidden = (f'<div style="display:none;max-height:0;overflow:hidden;opacity:0">{html.escape(preheader)}'
              f'{"&#847;&zwnj;&nbsp;" * 40}</div>' if preheader else "")
    link = (f'<p style="margin:24px 0 0"><a href="{html.escape(url)}" style="background:{ACCENT};color:#fff;'
            f'padding:10px 18px;border-radius:8px;text-decoration:none;font-weight:600">פתח את אטלס</a></p>' if url else "")
    return f"""<!doctype html><html lang="he" dir="rtl"><body style="margin:0;background:#f6f7f9;
font-family:Arial,Helvetica,sans-serif;color:#16181d">{hidden}<div dir="rtl" style="max-width:600px;margin:0 auto;padding:20px">
<div style="font-size:13px;color:{MUTED};margin-bottom:6px">🌐 אטלס · בוט שוק ההון</div>
<h1 style="font-size:20px;margin:0 0 16px">{title}</h1>{body}{link}
<p style="font-size:12px;color:{MUTED};margin-top:28px">את ההתראות של אטלס אפשר לשנות או לכבות באטלס ← הגדרות ← התראות במייל.</p>
</div></body></html>"""


def chart_png(p, trade, days=60):
    """The stock's last `days` closes as a PNG (mail apps show no SVG), with the entry (blue), the stop (red)
    and the target (green). No text, so no font is needed."""
    from PIL import Image, ImageDraw
    if not p or len(p["c"]) < 5:
        return None
    k = max(0, len(p["c"]) - days)
    closes, hi_, lo_ = p["c"][k:], p["h"][k:], p["l"][k:]
    lines = [(trade.get("entry"), ACCENT), (trade.get("stop") or trade.get("stop0"), BAD), (trade.get("target"), GOOD)]
    ys = hi_ + lo_ + [v for v, _ in lines if v]
    lo, hi = min(ys), max(ys)
    W, H, pad, s = 560, 150, 10, 2
    img = Image.new("RGB", (W * s, H * s), "white")
    d = ImageDraw.Draw(img)
    x = lambda i: (i + 0.5) / len(closes) * W * s
    y = lambda v: (pad + (hi - v) / ((hi - lo) or 1) * (H - 2 * pad)) * s
    for v, color in lines:
        if v:
            for x0 in range(0, W * s, 14 * s // 2):
                d.line([(x0, y(v)), (x0 + 4 * s, y(v))], fill=color, width=s)
    for i in range(len(closes)):
        d.line([(x(i), y(hi_[i])), (x(i), y(lo_[i]))], fill="#c9ced6", width=s)
    d.line([(x(i), y(c)) for i, c in enumerate(closes)], fill="#16181d", width=2 * s, joint="curve")
    img = img.resize((W, H), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


def strategy_name(kind):
    return {"test": "בדיקת מערכת", "manual": "ידני", "mentor": "🎓 המנטור"}.get(kind) or (equity.STRATEGIES.get(kind) or {}).get("name", kind)


def _tile(label, value, sub="", color=None, bg="#f8fafc"):
    """One tile of an entry's card: a small label, the value large, a line under it (tables: mail apps know no grid)."""
    return (f'<td width="50%" valign="top" style="padding:5px">'
            f'<div style="background:{bg};border:1px solid {LINE};border-radius:12px;padding:12px 14px">'
            f'<div style="font-size:12px;color:{MUTED}">{label}</div>'
            f'<div style="font-size:20px;font-weight:700;margin-top:3px{";color:" + color if color else ""}">{value}</div>'
            + (f'<div style="font-size:12px;color:{MUTED};margin-top:2px">{sub}</div>' if sub else "") + '</div></td>')


def _ladder(stop, entry, target):
    """Where the price stands between the stop and the target: a red stretch (the stop to the entry) and a green one
    (the entry to the target), each as long as its share of the way."""
    if not target or target <= entry or entry <= stop:
        return ""
    down = max(8, min(92, round((entry - stop) / (target - stop) * 100)))
    cell = lambda w, c, r: f'<td width="{w}%" style="background:{c};height:10px;border-radius:{r};font-size:0;line-height:0">&nbsp;</td>'
    lbl = lambda txt, al, c: f'<td style="font-size:12px;color:{c};text-align:{al};padding-top:4px;font-weight:700">{txt}</td>'
    return (f'<table width="100%" cellpadding="0" cellspacing="0" dir="ltr" style="margin:6px 0 2px"><tr>'
            f'{cell(down, BAD, "6px 0 0 6px")}{cell(100 - down, GOOD, "0 6px 6px 0")}</tr></table>'
            f'<table width="100%" cellpadding="0" cellspacing="0" dir="ltr"><tr>{lbl("🛑 " + _money(stop), "left", BAD)}'
            f'{lbl("כניסה " + _money(entry), "center", "#16181d")}{lbl("🎯 " + _money(target), "right", GOOD)}</tr></table>')


def _mentor_side(t):
    """(1.530) A mentor lot's side in the close mail's row, and "חלקי" for his reduce."""
    if t.get("strategy") != "mentor" and t.get("side") != "short":
        return ""
    return (" · שורט" if t.get("side") == "short" else " · לונג") + (" · חלקי" if t.get("mentor_part") else "")


def _mentor_said(t):
    """(1.530) His full message under a close mail, as the open mail has it (1.524)."""
    if not t.get("mentor_text"):
        return ""
    return (f'<div style="background:#fff;border:1px solid {LINE};border-radius:14px;padding:12px 14px;margin-top:10px">'
            f'<div style="font-size:14px;font-weight:700;margin-bottom:6px">💬 ההודעה המלאה של המנטור · {html.escape(t["symbol"])}'
            f'{_mentor_side(t)}</div>'
            f'<div dir="auto" style="white-space:pre-wrap;font-size:14px;line-height:1.5;color:#16181d">{html.escape(t["mentor_text"])}</div></div>')


def card_html(t, account, cid=None, mode="sim"):
    """An entry, as the owner asked (18.11.2026): everything about it in tiles, clear at a glance."""
    entry, stop, target, shares = t["entry"], t.get("stop") or t.get("stop0"), t.get("target"), t["shares"]
    k = -1 if t.get("side") == "short" else 1  # (the mentor's shorts: a short gains as the price falls; 1.493)
    win = (target - entry) * shares * k if target else None
    loss = (entry - stop) * shares * k
    S = equity.STRATEGIES.get(t["strategy"]) or {}
    badge = lambda txt, bg, c: (f'<span style="display:inline-block;background:{bg};color:{c};border-radius:999px;'
                                f'padding:4px 12px;font-size:13px;font-weight:700;margin:0 0 6px 6px">{txt}</span>')
    real = mode == "live"
    img = (f'<div style="background:#fff;border:1px solid {LINE};border-radius:14px;padding:12px 14px;margin-top:10px">'
           f'<div style="font-size:14px;font-weight:700;margin-bottom:6px">📊 חודשיים אחרונים</div>'
           f'<img src="cid:{cid[1:-1]}" width="540" style="width:100%;height:auto;display:block" alt="גרף">'
           f'<div style="font-size:11px;color:{MUTED};margin-top:4px">כחול: כניסה · אדום: סטופ · ירוק: יעד</div></div>' if cid else "")
    rows = [
        (_tile("💲 מחיר כניסה", _ltr(_money(entry)), f"נכנס ב-{html.escape(t.get('day') or t.get('in') or '')}"),
         _tile("📦 גודל הפוזיציה", _ltr(_money(entry * shares)), f"{shares} מניות · {_ltr(_pct(entry * shares / account))} מהתיק")),
        (_tile("🛑 סטופ", _ltr(_money(stop)), _ltr(_pct(stop / entry - 1, True)) + " מהכניסה", BAD, "#fef2f2"),
         _tile("🎯 יעד", _ltr(_money(target)) if target else "סטופ נגרר",
               _ltr(_pct(target / entry - 1, True)) + " מהכניסה" if target else "בלי יעד קבוע", GOOD, "#f0fdf4")),
        (_tile("📉 אם הסטופ נפגע", _ltr(_money(-loss, signed=True)), f"{_ltr(_pct(loss / account))} מהתיק", BAD, "#fef2f2"),
         _tile("📈 אם היעד נפגע", _ltr(_money(win, signed=True)) if win is not None else "–",
               f"{_ltr(_pct(win / account))} מהתיק" if win is not None else "הסטופ עולה עם המחיר", GOOD, "#f0fdf4")),
    ]
    rr = f"1 : {win / loss:.1f}" if win is not None and loss > 0 else "–"
    show = t.get("strategy") == "mentor" or k < 0  # (1.524: the mentor's entries say their side; Atlas's are all longs)
    side = (badge("⬇️ שורט", "#fee2e2", "#991b1b") if k < 0 else badge("⬆️ לונג", "#dcfce7", "#166534")) if show else ""
    of = f'<div style="font-size:13px;color:{MUTED};margin-top:2px">דרך {html.escape(t["symbol"])} על {html.escape(str(t["mentor_of"]))}</div>' if t.get("mentor_of") else ""
    said = (f'<div style="background:#fff;border:1px solid {LINE};border-radius:14px;padding:12px 14px;margin-top:10px">'
            f'<div style="font-size:14px;font-weight:700;margin-bottom:6px">💬 ההודעה המלאה של המנטור</div>'
            f'<div dir="auto" style="white-space:pre-wrap;font-size:14px;line-height:1.5;color:#16181d">{html.escape(t["mentor_text"])}</div></div>'
            if t.get("mentor_text") else "")
    after = ("הסטופ יורד עם המחיר ולא עולה אף פעם." if k < 0 else "הסטופ עולה עם המחיר ולא יורד אף פעם.")
    return f"""<div style="background:#fff;border:1px solid {LINE};border-radius:16px;padding:16px;margin-bottom:10px">
<div style="font-size:30px;font-weight:800;letter-spacing:.5px">{"📉" if k < 0 else "📈"} {html.escape(t["symbol"])}{(" · שורט" if k < 0 else " · לונג") if show else ""}</div>{of}
<div style="margin-top:8px">{side}{badge("💵 כסף אמיתי", "#dcfce7", "#166534") if real else badge("🧪 סימולציה", "#f1f5f9", "#475569")}{badge("🧭 " + html.escape(strategy_name(t["strategy"])), "#eef2ff", "#3730a3")}{badge("⚖️ סיכון / סיכוי " + rr, "#fef9c3", "#854d0e")}</div>
{f'<div style="font-size:13px;color:{MUTED};margin-top:2px">{html.escape(S["rule"])}</div>' if S.get("rule") else ""}
{_ladder(stop, entry, target)}</div>
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:separate;margin:0 -5px">{"".join(f"<tr>{a}{b}</tr>" for a, b in rows)}</table>
{img}
<div style="background:#eff6ff;border:1px solid #bfdbfe;border-radius:14px;padding:12px 14px;margin-top:10px;font-size:13px;color:#1e3a8a">
🔒 <b>מה קורה מעכשיו:</b> {after} כשהרווח מגיע לגובה הסיכון, הסטופ עובר לנקודת הכניסה, ומשם הטרייד כבר לא יכול להפסיד.</div>
{said}"""


# ---------- (1.605, the owner & advisor 18.12.2026) the radar's semi-automatic trading in the daily summary ----------
NYZ = ZoneInfo("America/New_York")
# (the owner, 19.12.2026: "לא מעניין אותי ה-SIM, תוציא אותו מהמייל. רק לאיסוף מידע": SIM goes on in the ledger and
#  the owner brain, never in the mail)
SEMI_MODES = (("LIVE", "💵 LIVE · כסף אמיתי", "#dcfce7", "#166534"), ("PAPER", "📝 PAPER · חשבון דמו של IBKR", "#e0f2fe", "#075985"))
MAIL_MODES = tuple(m for m, *_ in SEMI_MODES)
SEMI_WHY = {"ceiling": "🔺 תקרה", "floor": "🔻 רצפה", "stop": "🛑 סטופ", "trail": "📈 סטופ נגרר", "tp": "🎯 TP",
            "manual": "✋ ידני", "close": "✋ ידני", "outside": "↗️ נסגר מחוץ לרדאר", "exit": "פקודה אחרת"}
SEMI_SRC = {"armed": "▲ דריכה", "flame": "🔥 אייקון", "trade_mode": "🖐 מצב מסחר"}
SEMI_GROUPS = (("armed", "כניסה דרוכה (Armed ▲)"), ("manual", "כניסה ידנית (אייקון / מצב מסחר)"), ("unknown", "לא ידוע / ישן"))


def _semi_group(src):
    return "armed" if src == "armed" else "manual" if src in ("flame", "trade_mode") else "unknown"


def semi_day(now):
    """The trading day a summary sent at `now` is of (New York's date): before 9:30 there, and on a weekend, the weekday
    before (the summary that goes the next morning, after the quiet hours)."""
    d = dt.datetime.fromtimestamp(now, NYZ)
    day = d.date() if (d.hour, d.minute) >= (9, 30) else d.date() - dt.timedelta(days=1)
    while day.weekday() >= 5:
        day -= dt.timedelta(days=1)
    return day


def _num(x):
    try:
        return None if x in (None, "") else float(x)
    except (TypeError, ValueError):
        return None


def _mark(trade, sym, side):
    """What an open position is worth now: a long at the bid, a short at the ask (the last trade when there's none)."""
    try:
        q = trade._quote(sym) or {}
    except Exception:
        return None
    return (q.get("bid") if side == "long" else q.get("ask")) or q.get("last")


def _gain(side, avg, px, qty):
    return (px - avg) * qty if side == "long" else (avg - px) * qty


def semi_positions(atlas, now):
    """(day, positions): every semi-automatic / radar position of the trading day (opened on it) and every one still
    open. Each {sym, mode "LIVE"/"PAPER"/"SIM", side, source, group, opened, closed (None: open), qty0, adds, qty, avg,
    exit (the exit's price, or now's for an open one), pnl, fees (None: not known), cost (avg × shares), pct, why, open}.
    LIVE / PAPER: the trading mode's table (radar_trades, by the IBKR account it ran in); SIM: the semi robot's ledger
    and its book. pnl before the commissions, fees IBKR's commission reports (on the trade since 1.612), net = pnl - fees."""
    R = getattr(atlas, "radar", None)
    trade, semi = getattr(R, "trade", None), getattr(R, "semi", None)
    day = semi_day(now)
    t0 = dt.datetime.combine(day, dt.time(0, 0), NYZ).timestamp()
    t1 = t0 + 86400 + 3600  # (a day of 25 hours, the autumn's clock change)
    in_day = lambda ts: ts is not None and t0 <= ts < t1 and dt.datetime.fromtimestamp(ts, NYZ).date() == day
    out = []
    ledger = []
    if semi is not None:
        try:
            ledger = semi.ledger(1_000_000) or []
        except Exception as e:
            log.warning("semi mail: ledger: %s", e)
    live_exits = [r for r in ledger if r.get("mode") == "LIVE" and r.get("event") == "exit"]
    if trade is not None and getattr(trade, "_x", True):
        rows = trade._rows("WHERE (opened >= ? AND opened < ?) OR status IN ('sending', 'open') ORDER BY id", (t0, t1))
        for r in rows:
            eq = float(r.get("entry_qty") or 0)
            is_open = r.get("status") in ("sending", "open")
            if eq <= 0 or not r.get("avg") or not (is_open or in_day(r.get("opened"))):
                continue  # (an entry never filled: no position)
            side = "short" if r.get("side") == "short" else "long"
            avg, xq, xavg = float(r["avg"]), float(r.get("exit_qty") or 0), float(r.get("exit_avg") or 0)
            fills = [e for e in r.get("events") or [] if isinstance(e, dict) and e.get("kind") == "fill"]
            q0 = sum(float(e.get("qty") or 0) for e in fills if e.get("of") == "entry") or eq
            adds = len({e.get("order") for e in fills if e.get("of") == "add"}) or len((r.get("ids") or {}).get("adds") or [])
            try:
                src = semi.source_of(r["id"]) if semi is not None else "trade_mode"
            except Exception:
                src = "semi"
            fees, why = None, None
            try:  # (1.613, the review: IBKR's commissions, on the trade since 1.612: its pnl already net of them)
                paid = sum(float(e.get("usd") or 0) for e in r.get("events") or []
                           if isinstance(e, dict) and e.get("kind") == "fee")
            except (TypeError, ValueError):
                paid = 0.0
            if is_open:
                px = _mark(trade, r["sym"], side)
                part = _gain(side, avg, xavg, xq) if xq and xavg else 0.0  # (a part already sold)
                pnl = part + _gain(side, avg, px, float(r.get("qty") or 0)) if px else (part or None)
            else:
                px, pnl = (xavg or None), _num(r.get("pnl"))
                if r.get("status") == "closed_outside":
                    why = "outside"
                else:
                    near = [x for x in live_exits if x.get("sym") == r["sym"] and r.get("closed")
                            and abs((_num(x.get("ts")) or 0) - r["closed"]) < 600]
                    near.sort(key=lambda x: abs((_num(x.get("ts")) or 0) - r["closed"]))
                    if near:
                        if near[0].get("exit_reason") in SEMI_WHY and near[0].get("exit_reason") not in ("stop", "exit"):
                            why = near[0]["exit_reason"]
                        c = _num(near[0].get("commission"))
                        fees = c if c else None
                    if why is None:
                        last = next((e.get("of") for e in reversed(fills) if e.get("of") not in ("entry", "add")), None)
                        why = last or "manual"
            if paid:  # (the trade's own commissions: its closed pnl back to before them, the net below takes them once)
                fees = round(paid, 2)
                if not is_open and pnl is not None:
                    pnl = round(pnl + paid, 2)
            out.append({"sym": r["sym"], "mode": "PAPER" if r.get("mode") == "paper" else "LIVE", "side": side, "source": src,
                        "group": _semi_group(src), "opened": r.get("opened"), "closed": None if is_open else r.get("closed"),
                        "qty0": q0, "adds": adds, "qty": eq, "avg": avg, "exit": px, "pnl": pnl, "fees": fees,
                        "why": why, "open": is_open})
    # SIM: the ledger's entries, adds and exits in order, each stock's one position at a time; the open ones the book's
    pos = {}
    for r in ledger:
        if r.get("mode") != "SIM":
            continue
        sym, ev, ts = r.get("sym"), r.get("event"), _num(r.get("ts"))
        if ev == "entry":
            pos[sym] = {"sym": sym, "mode": "SIM", "side": "short" if r.get("side") == "short" else "long",
                        "source": r.get("source") or "", "opened": ts, "qty0": _num(r.get("qty")) or 0, "adds": 0,
                        "qty": _num(r.get("total_qty")) or _num(r.get("qty")) or 0, "avg": _num(r.get("avg")) or _num(r.get("price"))}
        elif ev == "add" and sym in pos:
            p = pos[sym]
            p.update(adds=p["adds"] + 1, qty=_num(r.get("total_qty")) or p["qty"], avg=_num(r.get("avg")) or p["avg"])
        elif ev == "exit":
            p = pos.pop(sym, None) or {"sym": sym, "mode": "SIM", "side": "short" if r.get("side") == "short" else "long",
                                       "source": "", "opened": None, "qty0": _num(r.get("qty")) or 0, "adds": 0}
            if not in_day(p["opened"] if p["opened"] is not None else ts):
                continue
            p.update(qty=_num(r.get("qty")) or p.get("qty") or 0, avg=_num(r.get("avg")) or p.get("avg"),
                     adds=int(_num(r.get("adds_count")) or p["adds"]), closed=ts, exit=_num(r.get("price")),
                     pnl=_num(r.get("pnl")), fees=_num(r.get("commission")) or None, why=r.get("exit_reason") or "", open=False)
            out.append(p)
    book = {}
    if semi is not None:
        try:
            book = semi._sim() or {}
        except Exception as e:
            log.warning("semi mail: SIM book: %s", e)
    for sym, b in book.items():
        if not b.get("qty") or not b.get("avg"):
            continue
        p = pos.get(sym) or {}
        side = "short" if b.get("side") == "short" else "long"
        px = _mark(trade, sym, side) if trade is not None else None
        out.append({"sym": sym, "mode": "SIM", "side": side, "source": b.get("source") or p.get("source") or "",
                    "opened": b.get("entry_ts") or p.get("opened"), "closed": None, "qty0": p.get("qty0") or b["qty"],
                    "adds": int(b.get("adds") or 0), "qty": float(b["qty"]), "avg": float(b["avg"]), "exit": px,
                    "pnl": _gain(side, float(b["avg"]), px, float(b["qty"])) if px else None, "fees": None, "why": None,
                    "open": True})
    for p in out:
        p["group"] = _semi_group(p["source"])
        p["cost"] = (p["avg"] or 0) * (p["qty"] or 0)
        p["net"] = None if p["pnl"] is None else p["pnl"] - (p["fees"] or 0)
        p["pct"] = p["net"] / p["cost"] if p["net"] is not None and p["cost"] else None
    out.sort(key=lambda p: (p["opened"] or 0, p["sym"]))
    return day, out


def semi_kpis(ps, unit=None):
    """One mode's figures, never another's: closed and open, the result in $ (net of the commissions known) and in % of
    the money put in (Σ result / Σ avg × shares) and of the base unit, the wins of the closed, by the entry's kind."""
    closed = [p for p in ps if not p["open"]]
    done = [p for p in closed if p["net"] is not None]
    wins = [p["net"] for p in done if p["net"] > 0]
    losses = [p["net"] for p in done if p["net"] <= 0]
    known = [p for p in ps if p["net"] is not None]
    total = sum(p["net"] for p in known)
    cost = sum(p["cost"] for p in known)
    groups = {}
    for g, _ in SEMI_GROUPS:
        mine = [p for p in ps if p["group"] == g]
        gd = [p for p in mine if not p["open"] and p["net"] is not None]
        groups[g] = {"n": len(mine), "closed": len(gd), "wins": sum(1 for p in gd if p["net"] > 0),
                     "net": sum(p["net"] for p in mine if p["net"] is not None)}
    return {"closed": len(closed), "open": len(ps) - len(closed), "total": total,
            "realized": sum(p["net"] for p in done), "unrealized": sum(p["net"] for p in known if p["open"]),
            "pct": total / cost if cost else None, "unit_pct": total / unit if unit else None,
            "wins": len(wins), "n": len(done), "win_rate": len(wins) / len(done) if done else None,
            "avg_win": sum(wins) / len(wins) if wins else None, "avg_loss": sum(losses) / len(losses) if losses else None,
            "fees_known": all(p["fees"] is not None for p in ps if not p["open"]) and bool(closed),
            "no_result": len(closed) - len(done), "groups": groups}


class AtlasMail:
    def __init__(self, notifier, atlas):
        self.n, self.atlas = notifier, atlas
        self.last = None  # the last trade mail: when, which kind, which mode, how many, sent
        self.daily_sent = None

    # ---------- settings (Atlas's own; the address and the server are Polymarket's) ----------
    def settings(self):
        stored = self.atlas._get("mail_settings", {}) or {}
        s = {**DEFAULTS, **stored}
        for k in SHARED_ONCE:  # (settings saved before each mode had its own: real money's start as they were)
            if k + "_live" not in stored and k in stored:
                s[k + "_live"] = stored[k]
        return s

    def update(self, changes):
        s = self.settings()
        for k, v in (changes or {}).items():
            if k not in DEFAULTS:
                continue
            if isinstance(DEFAULTS[k], bool):
                s[k] = bool(v)
            elif k.endswith("_every") or k.endswith("_every_live"):
                if not 1 <= int(v) <= 100:
                    raise ValueError("כל כמה טריידים: בין 1 ל-100")
                s[k] = int(v)
            else:
                if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(v)):
                    raise ValueError("שעה לא תקינה (למשל 23:30)")
                s[k] = str(v)
        self.atlas._set("mail_settings", s)
        return s

    def quiet_now(self, now, s=None, sfx=""):
        s = s or self.settings()
        if not s["quiet" + sfx]:
            return False
        local = dt.datetime.fromtimestamp(now, ZoneInfo(self.n.cfg.timezone))
        t = local.hour * 60 + local.minute
        a, b = (int(x[:2]) * 60 + int(x[3:]) for x in (s["quiet_from" + sfx], s["quiet_to" + sfx]))
        if a == b:
            return False  # (from a time to the same time: no quiet hours, never all day by mistake)
        return a <= t < b if a < b else (t >= a or t < b)

    def status(self):
        q, now = self.atlas.peek_mails(), time.time()
        s = self.settings()
        return dict(s, email=self.n.settings()["email"], configured=self.n.configured(),
                    waiting={"open": sum(1 for m in q if m["kind"] == "open"), "close": sum(1 for m in q if m["kind"] == "close")},
                    by_mode={mode: {"open": sum(1 for m in q if m["kind"] == "open" and m["mode"] == mode),
                                    "close": sum(1 for m in q if m["kind"] == "close" and m["mode"] == mode),
                                    "quiet_now": self.quiet_now(now, s, sfx),
                                    "daily_day": self.atlas._get("mail_daily_day" + sfx)} for mode, sfx in MODES},
                    last=self.last, last_error=self.n.last_error, daily_sent=self.daily_sent)

    # ---------- the loop (the notifier's, every few seconds) ----------
    def tick(self, now, can):
        s = self.settings()
        # A failure with IBKR is said at once, quiet hours or not (it may be costing real money).
        alerts = self.atlas._get("alert_mails", [])
        if alerts:
            self.atlas._set("alert_mails", [])
            if can:
                self.n._attempt(lambda: self.mail_alerts(alerts), "atlas alert")
        costs = self.atlas._get("cost_mails") or []  # (the research's cost passed another $10: the owner, 10.11.2026)
        if costs and can:
            self.atlas._set("cost_mails", [])
            self.n._attempt(lambda: self.mail_cost(costs[-1]), "atlas research cost")
        for mode, sfx in MODES:
            self._tick_mode(now, can, s, mode, sfx)
        self._tick_mentor(now, can, s)
        self._tick_videos(now, can, s)

    def _tick_videos(self, now, can, s):
        """(1.519, the owner 06.12.2026: "a mail with our summary of his videos") each video of his read, its own mail:
        his plan in it, each item with his words and its minute. In real money's quiet hours it waits for their end."""
        from .mentor_video import MAILS
        if not can or self.quiet_now(now, s, "_live"):
            return
        q = self.atlas._get(MAILS) or []
        if not q:
            return
        self.atlas._set(MAILS, [])
        for v in q:
            self.n._attempt(lambda v=v: self.n.send(*self.video_mail(v)), "atlas mentor video")

    def video_mail(self, v):
        """One video's plan, as the tab shows it: INFORMATION only."""
        from .mentor_video import NAMES
        tz = ZoneInfo(self.n.cfg.timezone)
        esc = html.escape
        link = f"https://youtu.be/{v['id']}"
        when = dt.datetime.fromtimestamp(v.get("ts") or time.time(), tz).strftime("%d.%m %H:%M")
        DIR = {"long": ("⬆️ לונג", "#2b8a3e"), "short": ("⬇️ שורט", "#c92a2a")}
        rows = []
        for it in v.get("items") or []:
            d, col = DIR.get(it.get("direction"), ("", MUTED))
            t = int(it.get("t") or 0)
            lv = (f'<b>{it["level"]:,.10g}</b>' + (' <span style="color:#c92a2a">(חשוד: רחוק מהמחיר, אולי נשמע לא נכון)</span>'
                                                  if it.get("flag") == "suspect" else "")) if it.get("level") is not None else ""
            until = dt.datetime.fromtimestamp(it["until"], tz).strftime("%d.%m") if it.get("until") else ""
            rows.append(f'<div style="background:#fff;border:1px solid {LINE};border-radius:12px;padding:12px 14px;margin:0 0 8px">'
                        f'<div style="font-size:15px"><b>{esc(NAMES.get(it.get("asset"), it.get("asset") or ""))}</b>'
                        f'{f" <span style=color:{col}>{d}</span>" if d else ""} {lv} '
                        f'<span style="color:{MUTED}">{esc(it.get("condition") or "")}</span></div>'
                        f'<div style="font-size:14px;line-height:1.6;margin-top:6px">"{esc(it.get("quote") or "")}"'
                        f' <a href="{esc(link, quote=True)}?t={t}" style="color:{ACCENT}">▶ {t // 60}:{t % 60:02d}</a></div>'
                        + (f'<div style="font-size:12px;color:{MUTED};margin-top:4px">עד {until}</div>' if until else "") + '</div>')
        how = {"youtube": "התמליל מיוטיוב", "owner": "התמליל שהדבקת"}.get(v.get("tx_from"), "התמליל")
        body = (f'<div style="font-size:13px;color:{MUTED};margin-bottom:8px">הסרטון מ-{when} · <a href="{esc(link, quote=True)}" style="color:{ACCENT}">{esc(link)}</a> · {how}</div>'
                + (f'<div style="font-size:16px;line-height:1.7;margin:0 0 14px" dir="auto">{esc(v.get("summary") or "")}</div>' if v.get("summary") else "")
                + ("".join(rows) or f'<p style="color:{MUTED}">לא נמצאו בסרטון רמות או תוכניות שאפשר לאמת מהמילים שלו.</p>')
                + (f'<p style="font-size:12px;color:{MUTED}">{v["dropped"]} דברים נוספים שהקריאה מצאה לא הוצגו: לא נמצאו מילה במילה בתמליל.</p>' if v.get("dropped") else "")
                + f'<p style="font-size:12px;color:{MUTED}">מידע בלבד: שום דבר מזה לא נכנס לפקודות. כל ציטוט הוא המילים שלו מהתמליל, והקישור קופץ לדקה בסרטון.</p>')
        first = re.sub(r"\s+", " ", v.get("summary") or "")[:70]
        return f"🎬 המנטור, התוכנית מהסרטון: {first}", shell("התוכנית שלו מהסרטון", body, self.n.url, first)

    MENTOR_GATHER = 20  # seconds the mentor's messages wait for the next one, so a burst goes as one mail

    def _tick_mentor(self, now, can, s):
        """The mentor's messages (the owner, 02.11.2026: "a mail with what the mentor writes us in Discord"): each as
        he wrote it, with what the system understood and did; a few in a row in one mail. In real money's quiet
        hours they wait, then go together."""
        lock = getattr(self.atlas, "mentor_mail_lock", None) or threading.Lock()
        with lock:
            q = self.atlas._get("mentor_mails", []) or []
            if not q:
                return
            q, held = self._mentor_settle(q, now, s)
            if not q:
                if held != (self.atlas._get("mentor_mails", []) or []):
                    self.atlas._set("mentor_mails", held)
                return
            # (1.512: a message that waits for the owner's decision goes at once, quiet hours or not, with its buttons: it
            #  waits an hour at most; and even when his messages' mails are off)
            # (1.527: a message not understood goes at once too ("urgent"): its text is the owner's to read now)
            ask = any(m.get("choices") or m.get("urgent") for m in q)
            if can and not ask and s["mentor_msgs"] and (self.quiet_now(now, s, "_live") or now - max(m["ts"] for m in q) < self.MENTOR_GATHER):
                return
            self.atlas._set("mentor_mails", held)
        if not s["mentor_msgs"]:
            q = [m for m in q if m.get("choices") or m.get("urgent")]
        if not (q and can):
            return
        relay, q = [m for m in q if m.get("relay")], [m for m in q if not m.get("relay")]
        for m in relay:  # (1.531: the relay's alarm, a mail of its own)
            self.n._attempt(lambda m=m: self.n.send(*self.relay_mail(m)), "atlas relay")
        if q:
            self.n._attempt(lambda: self.n.send(*self.mentor_mail(q)), "atlas mentor")

    def relay_mail(self, m):
        """(1.531) The relay's heartbeat / canary alarm (or its "✅"): what happened, his open positions, what to do."""
        body = (f'<div style="background:#fff;border:1px solid {LINE};border-radius:12px;padding:14px 16px">'
                f'<div style="font-size:15px;line-height:1.7" dir="auto">{html.escape(m.get("text") or "").replace(chr(10), "<br>")}</div></div>')
        return m["relay"], shell(m["relay"], body, self.n.url, re.sub(r"\s+", " ", m.get("text") or "")[:120])

    MENTOR_SETTLE = 90  # (1.530, item D) seconds a message being done waits for its outcome before its mail goes anyway

    POS_WAIT = 120  # (1.530) seconds a message that opened / closed a position waits for its position mail

    def _mentor_settle(self, q, now, s=None):
        """(1.530, item D) His messages' mails with what the system did: one sent to be done ("go" / "running" when it came)
        waits until it is done / skipped / failed / armed (MENTOR_SETTLE seconds at most), then goes with its outcome. One
        mail per message: a later one of the same message (its buttons, when it came to wait for the owner) takes its
        place. One that opened or closed a position: no mail of its own, the position mail has his full message (the
        owner: "שזה יהיה מחובר"); none queued for it in POS_WAIT seconds (mails off, not filled yet): its own, with the
        outcome. (ready, held)."""
        s = s or {}
        M = getattr(self.atlas, "mentor", None)
        last = {}
        for i, m in enumerate(q):
            if m.get("id"):
                last[m["id"]] = i
        ready, held = [], []
        for i, m in enumerate(q):
            if m.get("id") and last[m["id"]] != i:
                continue  # (the same message's later mail goes instead)
            if M is not None and m.get("id") and not m.get("choices") and not m.get("urgent"):
                try:
                    st, out = M.outcome(m["id"])
                except Exception as e:
                    log.warning("mentor outcome: %s", e)
                    st, out = None, ""
                if (m.get("status") in ("go", "running") and st in ("go", "running")
                        and now - (m.get("held_from") or m["ts"]) < self.MENTOR_SETTLE):
                    held.append(m)
                    continue
                if st == "done" and self._mentor_position(M, m["id"]):
                    kinds = ((self.atlas._get("mentor_pos_mail", {}) or {}).get(m["id"]) or {}).get("kinds") or []
                    if any(s.get(k + "_live", True) for k in kinds):
                        continue  # (its position mail carries it: none of its own)
                    if now - m["ts"] < self.POS_WAIT:
                        held.append(m)
                        continue
                if st and st != "info":  # (information: as it was)
                    m = {**m, "status": st, "outcome": out}
            ready.append(m)
        return ready, held

    @staticmethod
    def _mentor_position(M, sig_id):
        """(1.530) His message opened a position (an entry, an add, a flip's) or sold of one (an exit, a reduce)."""
        sig = M._state()["signals"].get(sig_id) or {}
        r = sig.get("result") or {}
        return bool(r.get("order") or r.get("sold") or r.get("orders"))

    def _tick_mode(self, now, can, s, mode, sfx):
        """One mode's mails, by its own settings and its own quiet hours: in them nothing of this mode goes
        (its trades wait, kept); when they end, one mail sums up what happened, then on as usual."""
        key = "mail_quiet_since" + sfx
        if self.quiet_now(now, s, sfx):
            if self.atlas._get(key) is None:
                self.atlas._set(key, now)
            return
        since = self.atlas._get(key)
        if since is not None:
            self.atlas._set(key, None)
            opened = self.atlas.take_mails("open", mode) if s["open" + sfx] else []
            closed = self.atlas.take_mails("close", mode) if s["close" + sfx] else []
            if (opened or closed) and can:
                ok, why = self.n._attempt(lambda: self.mail_night([m["trade"] for m in opened], [m["trade"] for m in closed], mode, since))
                self.atlas.record_mail([m["trade"] for m in opened], "open", ok, why)
                self.atlas.record_mail([m["trade"] for m in closed], "close", ok, why)
            elif opened or closed:  # (no mail server or address: kept as not sent, with why)
                self.atlas.record_mail([m["trade"] for m in opened], "open", False, "המייל לא מוגדר (כתובת או שרת מייל)")
                self.atlas.record_mail([m["trade"] for m in closed], "close", False, "המייל לא מוגדר (כתובת או שרת מייל)")
        q = self.atlas.peek_mails()
        for kind, mail in (("open", self.mail_opened), ("close", self.mail_closed)):
            mine = [m for m in q if m["kind"] == kind and m["mode"] == mode]
            if not mine:
                continue
            enabled = s[kind + sfx] and can
            # Every N trades (or every one), once nothing new came for QUIET_SECONDS.
            if enabled and (len(mine) < s[f"{kind}_every{sfx}"] or now - max(m["ts"] for m in mine) < QUIET_SECONDS):
                continue
            rows = [m["trade"] for m in self.atlas.take_mails(kind, mode)]
            if enabled:
                ok, why = self.n._attempt(lambda: mail(rows, mode), f"atlas {kind}/{mode}")
                self.last = {"ts": now, "kind": kind, "mode": mode, "trades": len(rows), "sent": ok}
                self.atlas.record_mail(rows, kind, ok, why)
            else:
                self.atlas.record_mail(rows, kind, False, "המייל לא מוגדר (כתובת או שרת מייל)" if not can else
                                       f"מייל {'הפתיחה' if kind == 'open' else 'הסגירה'} כבוי בהגדרות של אטלס")
        # (with real money on, only real money's summary: the owner, 02.11.2026; the simulation's is kept by its
        # day as usual, so it doesn't send a day it skipped once real money is off again)
        if s["daily" + sfx] and can and not (mode == "sim" and self.real_on()):
            self.maybe_daily(now, s, mode)
        elif mode == "sim" and s["daily"] and self.real_on():
            self._skip_daily(now, s)

    def real_on(self):
        """Real money on in Atlas (the same test as its live book)."""
        S = self.atlas.settings()
        return bool(S.get("ibkr_on") and S.get("ibkr_mode") == "live")

    def _due_day(self, now, s, sfx):
        local = dt.datetime.fromtimestamp(now, ZoneInfo(self.n.cfg.timezone))
        hh, mm = (int(x) for x in s["daily_time" + sfx].split(":"))
        due = local.date() if (local.hour, local.minute) >= (hh, mm) else local.date() - dt.timedelta(days=1)
        while due.weekday() >= 5:
            due -= dt.timedelta(days=1)
        return due

    def _skip_daily(self, now, s):
        """The simulation's summary of a day passed over while real money was on: marked as done, not sent."""
        due = self._due_day(now, s, "").isoformat()
        if (self.atlas._get("mail_daily_day") or "") < due:
            self.atlas._set("mail_daily_day", due)

    # ---------- the mails ----------
    def mail_cost(self, m):
        """The research's cost passed another COST_STEP dollars (spend.py): what it cost in all, since when, in how many
        researches, and an average trading day's."""
        since = dt.datetime.fromtimestamp(m["since"], ZoneInfo("Asia/Jerusalem")).strftime("%d.%m.%Y") if m.get("since") else "–"
        row = lambda k, v: (f'<tr><td style="padding:6px 0;color:{MUTED}">{k}</td>'
                            f'<td style="padding:6px 0;text-align:left;font-weight:700" dir="ltr">{v}</td></tr>')
        body = f"""<div style="background:#fff;border:1px solid {LINE};border-radius:14px;padding:18px">
<div style="font-size:18px;font-weight:800">💰 עלות המחקר עברה ${m['step']:,.0f}</div>
<div style="color:{MUTED};font-size:13px;margin:6px 0 10px">הניתוחים בכרטיס הטרייד והבדיקה העמוקה של האסטרטגיות (Claude וחיפוש ברשת). הפירוט בחדר הבקרה של אטלס, בכרטיס העלות.</div>
<table width="100%" cellpadding="0" cellspacing="0" style="font-size:14px">
{row("סה״כ עד עכשיו", f"${m['total']:,.2f}")}{row("מחקרים", f"{m['runs']:,}")}{row("מאז", since)}
{row("ממוצע ליום מסחר", f"${m['avg']:,.2f}" if m.get("avg") is not None else "–")}{row("היום", f"${m['today']:,.2f}" if m.get("today") is not None else "–")}
</table></div>"""
        self.n._safe_send(f"💰 אטלס: עלות המחקר עברה ${m['step']:,.0f} (סה״כ ${m['total']:,.2f})",
                          shell("עלות המחקר", body, self.n.url, f"סה״כ ${m['total']:,.2f}"))

    def mail_alerts(self, alerts):
        tz = ZoneInfo("America/New_York")
        rows = "".join(
            f'<tr><td style="padding:8px 0;border-top:1px solid {LINE};white-space:nowrap">{dt.datetime.fromtimestamp(a["ts"], tz):%H:%M} NY</td>'
            f'<td style="padding:8px 0;border-top:1px solid {LINE}"><b>{html.escape(a["where"])}</b>{" · " + html.escape(a["symbol"]) if a.get("symbol") else ""}'
            f'<br><span style="color:{MUTED};font-size:12px" dir="ltr">{html.escape(a["what"])}</span></td></tr>' for a in alerts)
        label = "כסף אמיתי" if any(a.get("mode") == "live" for a in alerts) else "Paper"
        body = f"""<div style="background:#fff;border:1px solid {BAD};border-radius:14px;padding:18px">
<div style="font-size:18px;font-weight:800;color:{BAD}">⚠️ תקלה במסחר באינטראקטיב · {label}</div>
<div style="color:{MUTED};font-size:13px;margin:6px 0 10px">איפה זה נכשל, ומה אינטראקטיב או IB Gateway החזירו. אותו פירוט באטלס, ב-Hub למעלה.</div>
<table width="100%" cellpadding="0" cellspacing="0" style="font-size:14px">{rows}</table></div>"""
        first = alerts[0]
        subject = f"⚠️ אטלס: {first['where']}{' · ' + first['symbol'] if first.get('symbol') else ''}" + (f" (+{len(alerts) - 1})" if len(alerts) > 1 else "")
        self.n._safe_send(subject, shell("תקלה באינטראקטיב", body, self.n.url, first["what"][:120]))

    def _prepared(self):
        with self.atlas.eq.lock:
            return self.atlas.eq.prepared

    def mail_opened(self, trades, mode):
        account = self.atlas.settings()["account"]
        prepared = self._prepared()
        parts, images = [], []
        for t in trades:
            png = chart_png(prepared.get(t["symbol"]), t)
            cid = None
            if png:
                from email.utils import make_msgid
                cid = make_msgid(domain="atlas")
                images.append((cid, png))
            parts.append((t, card_html(t, account, cid, mode), images[-1:] if cid else []))
        # (the owner, 18.11.2026: a mail of its own for each entry, its subject 📈 and the stock, the rest in the body)
        label = "סימולציה" if mode == "sim" else "כסף אמיתי"
        for t, card, imgs in parts:
            loss = (t["entry"] - (t.get("stop") or t["stop0"])) * t["shares"] * (-1 if t.get("side") == "short" else 1)
            preheader = f"{label} · {strategy_name(t['strategy'])} · נכנס ב-{_money(t['entry'])} · {_money(loss)} בסיכון"
            short = t.get("side") == "short"
            side = (" · שורט" if short else " · לונג") if short or t.get("strategy") == "mentor" else ""
            preheader = (side[3:] + " · " if side else "") + preheader
            self.n._safe_send(f"{'📉' if short else '📈'} {t['symbol']}{side}{_real(mode)}",
                              shell(f"נכנס טרייד · {label}", card, self.n.url, preheader), imgs)

    def mail_closed(self, trades, mode):
        total = sum(t["pnl"] for t in trades)
        color = GOOD if total >= 0 else BAD
        label = "סימולציה" if mode == "sim" else "כסף אמיתי"
        td = f'style="padding:8px 0;border-top:1px solid {LINE}"'
        rows = "".join(
            f'<tr><td {td}><b>{html.escape(t["symbol"])}</b>{_mentor_side(t)} · {html.escape(strategy_name(t["strategy"]))}<br>'
            f'<span style="color:{MUTED};font-size:12px">{_ltr(_money(t["entry"]))} ← {_ltr(_money(t["exit"]))} · {t.get("days", "–")} ימים</span></td>'
            f'<td {td}>{WHY.get(t.get("why"), t.get("why") or "")}</td>'
            f'<td style="padding:8px 0;border-top:1px solid {LINE};font-weight:700;color:{GOOD if t["pnl"] >= 0 else BAD}">'
            f'{_ltr(_money(t["pnl"], signed=True))}<br><span style="font-size:12px;font-weight:400">{_ltr(f"{t["r"]:+.2f}R") if t.get("r") is not None else ""}</span></td></tr>'
            for t in trades)
        body = f"""<div style="background:#fff;border:1px solid {LINE};border-radius:14px;padding:20px;text-align:center">
<div style="color:{MUTED};font-size:14px">{"רווח" if total >= 0 else "הפסד"} · {len(trades)} {"טרייד" if len(trades) == 1 else "טריידים"} · {label}</div>
<div style="font-size:44px;font-weight:800;color:{color};margin:6px 0">{_ltr(_money(total, signed=True))}</div></div>
<table width="100%" cellpadding="0" cellspacing="0" style="margin-top:12px;font-size:14px">{rows}</table>"""
        body += "".join(_mentor_said(t) for t in trades)  # (1.530: his exit's full message, as the entry's mail has it)
        mark = "✅" if total >= 0 else "❌"
        subject = (f"{mark} {trades[0]['symbol']} {_iso(_money(total, signed=True))}" if len(trades) == 1
                   else f"{mark} {len(trades)} עסקאות נסגרו · {_iso(_money(total, signed=True))}") + _real(mode)
        preheader = " · ".join(f"{t['symbol']} {_money(t['pnl'], signed=True)}" for t in trades) + f" · {label}"
        images = []
        if total > 0:
            gif = confetti_gif()
            if gif:
                from email.utils import make_msgid
                cid = make_msgid(domain="atlas")
                images.append((cid, gif, "gif"))
                body = (f'<img src="cid:{cid[1:-1]}" width="560" style="width:100%;height:auto;display:block;'
                        f'border-radius:14px;margin-bottom:12px" alt="🎉">') + body
        self.n._safe_send(subject, shell("טרייד נסגר" if len(trades) == 1 else f"נסגרו {len(trades)} טריידים", body,
                                         self.n.url, preheader), images)

    def mail_night(self, opened, closed, mode, since):
        label = "סימולציה" if mode == "sim" else "כסף אמיתי"
        total = sum(t["pnl"] for t in closed)
        td = f'style="padding:7px 4px;border-top:1px solid {LINE}"'
        closed_rows = "".join(f'<tr><td {td}><b>{html.escape(t["symbol"])}</b> · {html.escape(strategy_name(t["strategy"]))}</td><td {td}>{WHY.get(t.get("why"), "")}</td>'
                              f'<td {td}><b style="color:{GOOD if t["pnl"] > 0 else BAD}">{_ltr(_money(t["pnl"], signed=True))}</b></td></tr>' for t in closed)
        opened_rows = "".join(f'<tr><td {td}><b>{html.escape(t["symbol"])}</b>{(" · שורט" if t.get("side") == "short" else " · לונג") if t.get("strategy") == "mentor" or t.get("side") == "short" else ""} · {html.escape(strategy_name(t["strategy"]))}</td>'
                              f'<td {td}>{_ltr(_money(t["entry"]))}</td><td {td}>סטופ {_ltr(_money(t.get("stop") or t.get("stop0")))}</td></tr>' for t in opened)
        body = f"""<div style="background:#fff;border:1px solid {LINE};border-radius:14px;padding:20px;text-align:center">
<div style="color:{MUTED};font-size:14px">בשעות השקטות · {label}</div>
<div style="font-size:44px;font-weight:800;color:{GOOD if total >= 0 else BAD};margin:6px 0">{_ltr(_money(total, signed=True))}</div>
<div style="font-size:15px">{len(opened)} טריידים נפתחו · {len(closed)} נסגרו</div></div>
{f'<h2 style="font-size:16px;margin:20px 0 8px">נסגרו</h2><table width="100%" cellpadding="0" cellspacing="0" style="font-size:13px">{closed_rows}</table>' if closed else ""}
{f'<h2 style="font-size:16px;margin:20px 0 8px">נפתחו</h2><table width="100%" cellpadding="0" cellspacing="0" style="font-size:13px">{opened_rows}</table>' if opened else ""}"""
        subject = (f"🌙 אטלס בשעות השקטות: {len(opened)} נפתחו · {len(closed)} נסגרו"
                   + (f" · {_iso(_money(total, signed=True))}" if closed else "") + _real(mode))
        self.n._safe_send(subject, shell("מה קרה בשעות השקטות", body, self.n.url,
                                         f"{len(opened)} נפתחו, {len(closed)} נסגרו, {_money(total, signed=True)}"))

    LIVE_WAIT = 2 * 3600  # seconds the real money's summary waits for a reading of the account after its time

    def maybe_daily(self, now, s=None, mode="sim"):
        """The day's summary of one mode, at its time. Kept by the trading day it sums up (Monday to Friday),
        not by the date it goes out: a summary whose time falls in the quiet hours goes when they end, even
        the next morning, and a weekend sends none."""
        s = s or self.settings()
        sfx = "_live" if mode == "live" else ""
        due = self._due_day(now, s, sfx)
        key = "mail_daily_day" + sfx
        done = self.atlas._get(key)
        if done is not None and done >= due.isoformat():
            return
        if done is None:  # (the first time: from today on, never a summary of a day before it was on)
            self.atlas._set(key, due.isoformat())
            return
        if mode == "live":
            L = self.atlas.live_book(now)
            if not L:
                return  # (no real money: no real money's summary)
            # (the owner, 25.11.2026, of "Atlas · the day's summary: no connection to Interactive" at 22:30: "why did I get
            #  this mail, I am connected." The account is read every few minutes and the reading is kept in memory only:
            #  a restart of the server a while before the summary's time left it without one, and the summary went out
            #  then as "no connection". Now the summary waits for a fresh reading, up to LIVE_WAIT after its time;
            #  only then does it go with what there is, the last reading marked as such or none)
            hh, mm = (int(x) for x in s["daily_time" + sfx].split(":"))
            at = dt.datetime.combine(due, dt.time(hh, mm), ZoneInfo(self.n.cfg.timezone)).timestamp()
            if (L.get("never") or not L.get("connected")) and now < at + self.LIVE_WAIT:
                return
        self.atlas._set(key, due.isoformat())
        self.n._safe_send(*self.daily_mail(now, mode))
        self.daily_sent = now

    def daily_mail(self, now, mode="sim"):
        if mode == "live":
            return self.daily_mail_live(now)
        A = self.atlas
        v = A.paper_view() or {}
        account = A.settings()["account"]
        prepared = self._prepared()
        pic = equity.picture(prepared) if prepared.get("SPY") else None
        day = (v.get("last") or "")
        closed = [t for t in v.get("trades", []) if t.get("out") == day]
        opened = [t for t in v.get("open", []) if t.get("day") == day] + [t for t in closed if t.get("in") == day]
        today = v.get("today") or 0.0
        color = lambda x: GOOD if (x or 0) >= 0 else BAD
        td = f'style="padding:7px 4px;border-top:1px solid {LINE}"'
        trades = "".join(
            f'<tr><td {td}><b>{html.escape(t["symbol"])}</b> · {html.escape(strategy_name(t["strategy"]))}</td><td {td}>{"נסגר: " + WHY.get(t.get("why"), "") if t in closed else "נפתח"}</td>'
            f'<td style="padding:7px 4px;border-top:1px solid {LINE};font-weight:700;color:{color(t.get("pnl"))}">{_ltr(_money(t.get("pnl"), signed=True)) if t.get("pnl") is not None else ""}</td></tr>'
            for t in closed + [t for t in opened if t not in closed])
        opens = "".join(
            f'<tr><td {td}><b>{html.escape(t["symbol"])}</b></td><td {td}>{_ltr(_money(t["entry"]))} → עכשיו {_ltr(_money(t["price"]))}</td>'
            f'<td style="padding:7px 4px;border-top:1px solid {LINE};font-weight:700;color:{color(t["pnl"])}">{_ltr(_money(t["pnl"], signed=True))}</td></tr>'
            for t in v.get("open", []))
        learned = sorted((h for b in A.brain().values() for h in (b.get("history") or []) if h["kept"] and h["ts"] > now - 86400),
                         key=lambda h: -h["ts"])
        verdict = {"risk_on": "🟢 השוק בעד", "mixed": "🟡 מעורב", "risk_off": "🔴 השוק נגד"}.get((pic or {}).get("verdict"), "–")
        body = f"""<div style="background:#fff;border:1px solid {LINE};border-radius:14px;padding:20px;text-align:center">
<div style="color:{MUTED};font-size:14px">רווח / הפסד היום · סימולציה</div>
<div style="font-size:44px;font-weight:800;color:{color(today)};margin:6px 0">{_ltr(_money(today, signed=True))}</div>
<div style="font-size:15px">שווי התיק {_ltr(_money(v.get("value")))} · השבוע <b style="color:{color(v.get("week"))}">{_ltr(_money(v.get("week"), signed=True))}</b>
 · החודש <b style="color:{color(v.get("month"))}">{_ltr(_money(v.get("month"), signed=True))}</b></div>
<div style="font-size:13px;color:{MUTED};margin-top:6px">מההתחלה {_ltr(_money(v.get("total"), signed=True))} · בסיכון עכשיו {_ltr(_money(v.get("open_risk")))} ({_ltr(_pct((v.get("open_risk") or 0) / account))} מהתיק)</div></div>
<p style="font-size:14px;margin:14px 0 0">השוק: <b>{verdict}</b>{f" · S&P {_ltr(_pct(pic.get('spy_5d'), True))} בחמישה ימים" if pic else ""}</p>
<h2 style="font-size:16px;margin:22px 0 8px">הטריידים של היום</h2>
{f'<table width="100%" cellpadding="0" cellspacing="0" style="font-size:13px">{trades}</table>' if trades else f'<p style="color:{MUTED};font-size:14px">אין טריידים היום.</p>'}
<h2 style="font-size:16px;margin:22px 0 8px">פתוחים עכשיו ({len(v.get("open", []))})</h2>
{f'<table width="100%" cellpadding="0" cellspacing="0" style="font-size:13px">{opens}</table>' if opens else f'<p style="color:{MUTED};font-size:14px">אין.</p>'}
<h2 style="font-size:16px;margin:22px 0 8px">מה המוח למד היום</h2>
<ul style="margin:0;padding-inline-start:20px;font-size:14px;line-height:1.7">{"".join(f"<li>{html.escape(strategy_name(h['strategy']))}: {html.escape(', '.join(f'{k} {x}' for k, x in h['change'].items()))}</li>" for h in learned[:8]) or "<li>לא נשמר שינוי היום</li>"}</ul>"""
        body += self._semi_section(now)  # (1.605: the radar's semi-automatic trading, each mode apart)
        date = dt.datetime.fromtimestamp(now, ZoneInfo(self.n.cfg.timezone)).strftime("%d.%m")
        return (f"📊 אטלס · סיכום היום: {_iso(_money(today, signed=True))}",
                shell(f"סיכום יומי · {date}", body, self.n.url, f"שווי התיק {_money(v.get('value'))} · החודש {_money(v.get('month'), signed=True)}"))

    def daily_mail_live(self, now):
        """The real account's day (IBKR's figures), as the owner asked (02.11.2026: "clearer: cards, then the stocks in
        a table as we have now"): four cards (opened today, open now, P&L today, P&L overall), then the positions in
        the dashboard's table (P&L, today's, entry to now, size, stop and target) and what closed today. Atlas' own
        book; the mentor's the same way under it, when it has anything."""
        L = self.atlas.live_book(now) or {}
        if L.get("never"):
            body = f'<p style="font-size:15px">אין עדיין קריאה של החשבון האמיתי: IB Gateway לא ענה{" (" + html.escape(L["error"]) + ")" if L.get("error") else ""}.</p>'
            body += self._semi_section(now)  # (the radar's own table: read here, whatever IBKR answers)
            return ("💵 אטלס · סיכום היום: אין חיבור לאינטראקטיב", shell("סיכום יומי · כסף אמיתי", body, self.n.url, "אין חיבור לאינטראקטיב"))
        B = L.get("atlas") or {"positions": [], "today": None, "week": None, "month": None, "open_risk": 0.0, "value": 0.0}
        today = B.get("today")  # (Atlas' own book: the owner's own positions in the account aren't in its summary)
        stale = "" if L.get("connected") else f'<p style="color:{BAD};font-size:13px">⚠️ אין חיבור לאינטראקטיב כרגע: המספרים מהקריאה האחרונה.</p>'
        body = (f"{stale}{self._live_cards(B)}"
                f'<p style="font-size:13px;color:{MUTED};margin:10px 0 0;text-align:center">השבוע {self._signed(B.get("week"))} · החודש {self._signed(B.get("month"))}'
                f' · אטלס בתיק {_ltr(_money(B.get("value")))} · בסיכון {_ltr(_money(B.get("open_risk")))}<br>'
                f'החשבון כולו ({html.escape(str(L.get("account") or ""))}) {_ltr(_money(L.get("value")))} · מזומן {_ltr(_money(L.get("cash")))}</p>'
                f'{self._live_tables(B)}')
        Mn = L.get("mentor") or {}
        if Mn.get("positions") or Mn.get("closed") or Mn.get("entered"):
            body += (f'<h2 style="font-size:17px;margin:30px 0 4px;padding-top:16px;border-top:2px solid {LINE}">🎓 הטריידים של המנטור</h2>'
                     f'{self._live_cards(Mn)}{self._live_tables(Mn)}')
        body += self._semi_section(now)  # (1.605: the radar's semi-automatic trading, each mode apart)
        date = dt.datetime.fromtimestamp(now, ZoneInfo(self.n.cfg.timezone)).strftime("%d.%m")
        pre = (f"היום {_money(today, signed=True) if today is not None else '–'} · כולל {_money(B.get('total'), signed=True) if B.get('total') is not None else '–'}"
               f" · {B.get('entered') or 0} נפתחו · {len(B.get('positions') or [])} פתוחים")
        return (f"💵 אטלס · סיכום היום בכסף אמיתי: {_iso(_money(today, signed=True)) if today is not None else '–'}",
                shell(f"סיכום יומי · כסף אמיתי · {date}", body, self.n.url, pre))

    def _semi_section(self, now):
        """(1.605) The radar's semi-automatic trading of the day, as the owner & advisor asked (18.12.2026): each mode
        that ran (LIVE, PAPER; SIM never: data only, the owner 19.12) its own block, never summed together: its figures, then its positions. Never breaks
        the summary: what fails here is logged and left out."""
        try:
            return self._semi_html(now)
        except Exception as e:
            log.warning("daily mail: the semi-automatic section: %s", e)
            return ""

    def _semi_html(self, now, ps=None):
        day = semi_day(now)
        if ps is None:
            day, ps = semi_positions(self.atlas, now)
        ps = [p for p in ps if p["mode"] in MAIL_MODES]  # (SIM: data only, never in the mail)
        semi = getattr(getattr(self.atlas, "radar", None), "semi", None)
        try:
            unit = float((semi.settings() or {}).get("entry_usd") or 0) if semi is not None else None
        except Exception:
            unit = None
        head = (f'<h2 style="font-size:17px;margin:30px 0 4px;padding-top:16px;border-top:2px solid {LINE}">'
                f'🎯 סמי אטלס (המסחר החצי-אוטומטי ברדאר) · {day:%d.%m}</h2>')
        if not ps:
            return head + f'<p style="color:{MUTED};font-size:14px">לא היו היום פוזיציות בסמי.</p>'
        out = [head, f'<div style="font-size:12px;color:{MUTED};margin-bottom:6px">הפוזיציות שנפתחו היום ואלה שעדיין פתוחות. '
                     f'כל מצב בנפרד: התוצאות של LIVE ושל PAPER לא מתחברות. השעות לפי ניו יורק.</div>']
        for mode, label, bg, fg in SEMI_MODES:
            mine = [p for p in ps if p["mode"] == mode]
            if mine:
                out.append(self._semi_block(mine, label, bg, fg, unit))
        return "".join(out)

    def _semi_block(self, ps, label, bg, fg, unit):
        K = semi_kpis(ps, unit)
        color = lambda x: MUTED if x is None else GOOD if x >= 0 else BAD
        money = lambda x: "–" if x is None else _ltr(_money(x, signed=True))
        fees = "אחרי עמלות IBKR" if K["fees_known"] else "לפני עמלות (העמלה לא ידועה)"
        pct = " · ".join(x for x in (
            f"{_ltr(_pct(K['pct'], True))} על הכסף שהושקע" if K["pct"] is not None else "",
            f"{_ltr(_pct(K['unit_pct'], True))} מיחידת הבסיס ({_ltr(_money(unit, 0))})" if K["unit_pct"] is not None else "") if x)
        sub = (f"{pct}<br>ממומש {money(K['realized'])} · פתוח {money(K['unrealized'])} · {fees}"
               + (f"<br>{K['no_result']} סגורות בלי תוצאה ידועה (לא נספרו)" if K["no_result"] else ""))
        wr = (_ltr(f"{K['win_rate'] * 100:.1f}% ({K['wins']}/{K['n']})") if K["win_rate"] is not None else "–")
        avg = f"רווח ממוצע {money(K['avg_win'])} · הפסד ממוצע {money(K['avg_loss'])}" if K["n"] else "אין עדיין סגורות"
        tiles = (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:separate;margin:0 -5px">'
                 f'<tr>{_tile("📦 מספר פוזיציות", _ltr(f"סגורות: {K['closed']} | פתוחות: {K['open']}"))}'
                 f'{_tile("💰 רווח / הפסד כללי", money(K["total"]), sub, color(K["total"]))}</tr>'
                 f'<tr>{_tile("🏆 אחוז הצלחה", wr, avg)}{self._semi_groups(K)}</tr></table>')
        return (f'<div style="margin:16px 0 6px"><span style="display:inline-block;background:{bg};color:{fg};border-radius:999px;'
                f'padding:4px 12px;font-size:13px;font-weight:700">{label}</span></div>{tiles}{self._semi_table(ps)}')

    def _semi_groups(self, K):
        """The armed entries against the owner's own (the flame, the trading mode's buttons): how many, their wins, their result."""
        rows = []
        for g, name in SEMI_GROUPS:
            G = K["groups"][g]
            if g == "unknown" and not G["n"]:
                continue
            wr = f"{G['wins'] / G['closed'] * 100:.0f}% ({G['wins']}/{G['closed']})" if G["closed"] else "–"
            rows.append(f'<div style="margin-top:4px"><b>{name}</b><br>{G["n"]} פוזיציות · הצלחה {_ltr(wr)} · '
                        f'<b style="color:{GOOD if G["net"] >= 0 else BAD}">{_ltr(_money(G["net"], signed=True))}</b></div>')
        return (f'<td width="50%" valign="top" style="padding:5px"><div style="background:#f8fafc;border:1px solid {LINE};'
                f'border-radius:12px;padding:12px 14px"><div style="font-size:12px;color:{MUTED}">🧭 פירוט לפי סוג כניסה</div>'
                f'<div style="font-size:12px;line-height:1.5">{"".join(rows)}</div></div></td>')

    @staticmethod
    def _semi_table(ps):
        """Every position of the mode, one row each, the columns the owner & advisor listed."""
        th = f'style="padding:5px 3px;font-size:10px;color:{MUTED};font-weight:600;text-align:right;border-bottom:1px solid {LINE};vertical-align:bottom"'
        td = f'style="padding:6px 3px;border-top:1px solid {LINE};vertical-align:top"'
        nw = f'style="padding:6px 3px;border-top:1px solid {LINE};vertical-align:top;white-space:nowrap"'
        hm = lambda ts: dt.datetime.fromtimestamp(ts, NYZ).strftime("%H:%M") if ts else "–"
        cols = ("סימול", "מצב (LIVE/PAPER)", "מקור כניסה (דריכה ▲ / אייקון)", "שעת כניסה (ניו יורק)", "שעת יציאה / פתוח",
                "כמות (+ חיזוקים)", "מחיר כניסה ממוצע", "מחיר יציאה / נוכחי", "P&amp;L ($)", "P&amp;L (%)",
                "סיבת יציאה (תקרה / סטופ / ידני)")
        rows = []
        for p in ps:
            c = MUTED if p["net"] is None else GOOD if p["net"] >= 0 else BAD
            side = ' <span style="font-size:10px;color:#991b1b">שורט</span>' if p["side"] == "short" else ""
            qty = f'{p["qty0"]:g}' + (f'<br><span style="font-size:10px;color:{MUTED}">+{p["adds"]} חיזוק{"ים" if p["adds"] > 1 else ""} = {p["qty"]:g}</span>'
                                      if p["adds"] else "")
            out_t = '<b style="color:#1d4ed8">פתוח</b>' if p["open"] else hm(p["closed"])
            px = (f'עכשיו {_ltr(_money(p["exit"]))}' if p["exit"] else "עכשיו –") if p["open"] else _ltr(_money(p["exit"]))
            why = "–" if p["open"] else SEMI_WHY.get(p["why"], html.escape(str(p["why"] or "–")))
            src = SEMI_SRC.get(p["source"], "לא ידוע / ישן")
            rows.append(f'<tr><td {td}><b>{html.escape(str(p["sym"]))}</b>{side}</td><td {td}>{p["mode"]}</td><td {td}>{src}</td>'
                        f'<td {nw}>{hm(p["opened"])}</td><td {nw}>{out_t}</td><td {td}>{qty}</td>'
                        f'<td {nw}>{_ltr(_money(p["avg"]))}</td><td {nw}>{px}</td>'
                        f'<td style="padding:6px 3px;border-top:1px solid {LINE};vertical-align:top;white-space:nowrap;font-weight:700;color:{c}">'
                        f'{_ltr(_money(p["net"], signed=True)) if p["net"] is not None else "–"}</td>'
                        f'<td style="padding:6px 3px;border-top:1px solid {LINE};vertical-align:top;white-space:nowrap;color:{c}">{_ltr(_pct(p["pct"], True))}</td>'
                        f'<td {td}>{why}</td></tr>')
        return (f'<table width="100%" cellpadding="0" cellspacing="0" style="font-size:11px;border-collapse:collapse;margin-top:8px">'
                f'<tr>{"".join(f"<th {th}>{h}</th>" for h in cols)}</tr>{"".join(rows)}</table>')

    @staticmethod
    def _signed(x):
        if x is None:
            return "–"
        return f'<b style="color:{GOOD if x >= 0 else BAD}">{_ltr(_money(x, signed=True))}</b>'

    def _live_cards(self, B):
        """Four cards, two by two (tables: what every mail program shows as laid out)."""
        pos = B.get("positions") or []
        entered, still, shut = B.get("entered") or 0, B.get("entered_open") or 0, len(B.get("closed") or [])
        today, total, open_pnl = B.get("today"), B.get("total"), B.get("open_pnl")
        if open_pnl is None:
            open_pnl = sum(p.get("unrealized") or 0 for p in pos)
        wr = B.get("win_rate")
        color = lambda x: MUTED if x is None else GOOD if x >= 0 else BAD
        money = lambda x: "–" if x is None else _ltr(_money(x, signed=True))

        def card(label, big, sub, c="#16181d"):
            return (f'<td width="50%" valign="top" style="padding:5px"><div style="background:#fff;border:1px solid {LINE};border-radius:12px;'
                    f'padding:14px 12px;text-align:center"><div style="font-size:13px;color:{MUTED}">{label}</div>'
                    f'<div style="font-size:30px;font-weight:800;color:{c};margin:4px 0 2px">{big}</div>'
                    f'<div style="font-size:12px;color:{MUTED}">{sub}</div></div></td>')
        r1 = (card("🟢 נפתחו היום", entered, f"{still} עדיין פתוחים · {shut} נסגרו היום" if entered or shut else "לא נפתח טרייד היום")
              + card("📂 פתוחים עכשיו", len(pos), f"בשווי {_ltr(_money(sum(p.get('value') or 0 for p in pos)))}" if pos else "אין פוזיציות פתוחות"))
        r2 = (card("📅 P&amp;L היום", money(today), f"ממומש {_ltr(_money(B.get('realized_today') or 0, signed=True))}" if B.get("realized_today") is not None else "סגורים ופתוחים", color(today))
              + card("💰 P&amp;L כולל", money(total),
                     f"פתוח {_ltr(_money(open_pnl, signed=True))} · {B.get('trades') or 0} נסגרו{f' · {wr * 100:.0f}% הצליחו' if wr is not None else ''}", color(total)))
        return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>{r1}</tr><tr>{r2}</tr></table>'

    def _live_tables(self, B):
        """The positions as on the dashboard, and what closed today."""
        color = lambda x: MUTED if x is None else GOOD if x >= 0 else BAD
        th = f'style="padding:6px 4px;font-size:11px;color:{MUTED};font-weight:600;text-align:right;border-bottom:1px solid {LINE}"'
        td = f'style="padding:8px 4px;border-top:1px solid {LINE};vertical-align:top"'
        small = f'style="font-size:11px;color:{MUTED}"'

        def pnl(x, pct):
            if x is None:
                return "–"
            return (f'<b style="color:{color(x)}">{_ltr(_money(x, signed=True))}</b>'
                    + (f'<br><span style="font-size:11px;color:{color(x)}">{_ltr(_pct(pct, True))}</span>' if pct is not None else ""))
        rows = []
        for p in sorted(B.get("positions") or [], key=lambda p: -(p.get("value") or 0)):
            cost, price, sh = p.get("avg_cost"), p.get("price"), p.get("shares") or 0
            r = price / cost - 1 if cost and price else None
            who = strategy_name(p["strategy"]) if p.get("strategy") else ""
            stop, target = p.get("stop"), p.get("target")
            st = (f'{_ltr(_money(stop))}' if stop else "–") + (f'<br><span {small}>יעד {_ltr(_money(target))}</span>' if target else "")
            rows.append(f'<tr><td {td}><b>{html.escape(p["symbol"])}</b><br><span {small}>{sh:g} מניות{" · " + html.escape(who) if who else ""}</span></td>'
                        f'<td {td}>{pnl(p.get("unrealized"), r)}</td><td {td}>{pnl(p.get("day_usd"), p.get("day_pct"))}</td>'
                        f'<td style="padding:8px 4px;border-top:1px solid {LINE};vertical-align:top;white-space:nowrap">{_ltr(_money(cost))}<br><span {small}>→ {_ltr(_money(price))}</span></td>'
                        f'<td {td}>{_ltr(_money(p.get("value") if p.get("value") is not None else (price or 0) * sh))}</td><td {td}>{st}</td></tr>')
        head = (f'<tr><th {th}>מניה</th><th {th}>P&amp;L</th><th {th}>P&amp;L היום</th><th {th}>כניסה → עכשיו</th>'
                f'<th {th}>גודל</th><th {th}>סטופ / יעד</th></tr>')
        out = (f'<h2 style="font-size:16px;margin:24px 0 8px">📂 הפוזיציות ({len(rows)})</h2>'
               + (f'<table width="100%" cellpadding="0" cellspacing="0" style="font-size:13px;border-collapse:collapse">{head}{"".join(rows)}</table>'
                  if rows else f'<p style="color:{MUTED};font-size:14px">אין פוזיציות פתוחות.</p>'))
        shut = []
        for t in B.get("closed") or []:
            why = WHY.get(t.get("why"), "")
            way = (f'{_ltr(_money(t["entry"]))} → {_ltr(_money(t["exit"]))}' if t.get("entry") and t.get("exit") else "")
            shut.append(f'<tr><td {td}><b>{html.escape(t["symbol"])}</b><br><span {small}>{html.escape(strategy_name(t["strategy"])) if t.get("strategy") else ""}</span></td>'
                        f'<td {td}>{why}</td><td {td}>{way}</td><td {td}>{pnl(t.get("pnl"), None)}</td></tr>')
        if shut:
            out += (f'<h2 style="font-size:16px;margin:24px 0 8px">✅ נסגרו היום ({len(shut)})</h2>'
                    f'<table width="100%" cellpadding="0" cellspacing="0" style="font-size:13px;border-collapse:collapse">'
                    f'<tr><th {th}>מניה</th><th {th}>למה</th><th {th}>כניסה → יציאה</th><th {th}>P&amp;L</th></tr>{"".join(shut)}</table>')
        return out

    def mentor_mail(self, msgs):
        tz = ZoneInfo(self.n.cfg.timezone)
        ST = {"unclear": "❓ לא הובן", "go": "📤 נשלח לביצוע", "armed": "⏳ ממתין למחיר", "waiting": "🟡 ממתין לאישורך", "unsupported": "🚧 עוד לא נתמך",
              "off": "כבוי בהגדרות", "info": "ℹ️ מידע (לא טרייד)", "done": "✅ בוצע", "error": "⚠️ תקלה",
              "running": "⚙️ מבוצע אוטומטית", "relay": "", "skipped": "⏭️ לא בוצע", "queued": "🌙 בתור לפתיחת המסחר", "expired": "⌛ פג תוקף",
              "sent": "📤 נשלח לביצוע", "split": "✂️ פוצל לפי נכס"}
        cards = []
        for m in msgs:
            when = dt.datetime.fromtimestamp(m["ts"], tz).strftime("%H:%M")
            text = html.escape(m.get("text") or "").replace("\n", "<br>")
            meta = " · ".join(x for x in (ST.get(m.get("status"), ""), html.escape(m.get("what") or "") if m.get("status") != "info" else "",
                                          html.escape(m.get("why") or "") if not m.get("outcome") else "") if x)
            if m.get("outcome"):  # (1.530, item D: what the system did with it)
                meta += f'<div style="color:#212529;font-size:13px;margin-top:4px"><b>מה נעשה:</b> {html.escape(m["outcome"])}</div>'

            cards.append(f'<div style="background:#fff;border:1px solid {LINE};border-radius:12px;padding:14px 16px;margin:0 0 10px">'
                         f'<div style="font-size:12px;color:{MUTED};margin-bottom:6px">{when}{" · " + html.escape(m["author"]) if m.get("author") else ""}'
                         f'{" · <b>" + html.escape(m["symbol"]) + "</b>" if m.get("symbol") else ""}</div>'
                         f'<div style="font-size:15px;line-height:1.6;white-space:normal">{text}</div>'
                         + (f'<div style="font-size:12px;color:{ACCENT};margin-top:8px">{meta}</div>' if meta else "")
                         + self._mentor_buttons(m) + '</div>')
        first = msgs[-1]
        head = (first.get("symbol") + ": " if first.get("symbol") else "") + re.sub(r"\s+", " ", first.get("text") or "")[:60]
        subject = ("✋ " if any(m.get("choices") for m in msgs) else "") + f"🎓 המנטור: {head}" + (f" (+{len(msgs) - 1})" if len(msgs) > 1 else "")
        title = "הודעה מהמנטור" if len(msgs) == 1 else f"{len(msgs)} הודעות מהמנטור"
        return subject, shell(title, "".join(cards), self.n.url, re.sub(r"\s+", " ", first.get("text") or "")[:120])

    def _mentor_buttons(self, m):
        """(1.512, the owner: "every mail that needs my decision: approve / decline buttons in it") a waiting message's
        buttons: each a link to a page that says what it does, signed, good while the signal waits (an hour)."""
        from .mentor import ACT_PATH, Mentor, act_token
        if not (m.get("choices") and m.get("id")):
            return ""
        base = (self.n.url or "").rstrip("/")
        if not base:
            return f'<div style="font-size:13px;color:{MUTED};margin-top:10px">ממתין להחלטה שלך בדשבורד (אין כתובת לאתר: POLYBOT_URL)</div>'
        exp = m["ts"] + Mentor.WAIT + 300
        out = []
        for choice, label in m["choices"]:
            href = html.escape(f"{base}{ACT_PATH}?t={act_token(m['id'], choice, exp)}", quote=True)
            bg, fg = ("#fff", "#495057") if choice == "no" else (ACCENT, "#fff")
            out.append(f'<a href="{href}" style="display:inline-block;margin:10px 0 0 8px;padding:10px 16px;border-radius:10px;'
                       f'border:1px solid {LINE};background:{bg};color:{fg};font-weight:600;font-size:14px;text-decoration:none">'
                       f'{html.escape(label)}</a>')
        return '<div style="margin-top:4px">' + "".join(out) + '</div>'

    def send_test(self):
        with self.n.allow("manual"):
            self._send_test()

    def _send_test(self):
        self.n.send("בדיקה: ההתראות של אטלס עובדות",
                    shell("ההתראות עובדות ✓", "<p>מעכשיו יגיעו לכאן מיילים על כל טרייד של אטלס שנפתח ונסגר, וסיכום יומי.</p>", self.n.url))

    def send_daily_now(self, mode="sim"):
        if not (self.n.configured() and self.n.settings()["email"]):
            raise ValueError("אין כתובת מייל או ששרת המייל לא מוגדר")
        if mode == "live" and not self.atlas.live_book(time.time()):
            raise ValueError("אין מסחר בכסף אמיתי פעיל באטלס: אין סיכום של החשבון האמיתי")
        with self.n.allow("manual"):
            self.n.send(*self.daily_mail(time.time(), mode))
        self.daily_sent = time.time()

    def resend(self, trade_id, kind):
        if kind not in ("open", "close"):
            raise ValueError("bad request")
        if not (self.n.configured() and self.n.settings()["email"]):
            raise ValueError("המייל לא מוגדר (כתובת או שרת מייל)")
        book = self.atlas.paper_book() or {}
        t = next((x for x in (book.get("trades") or []) + (book.get("open") or []) if x.get("id") == trade_id), None)
        if t is None:
            raise ValueError("אין עסקה כזאת")
        if kind == "close" and t in (book.get("open") or []):
            raise ValueError("העסקה עוד פתוחה: מייל הסגירה יוצא כשהיא נסגרת")
        t = {**t, "day": t.get("day") or t.get("in")}
        with self.n.allow("manual"):
            ok, why = self.n._attempt(lambda: (self.mail_opened if kind == "open" else self.mail_closed)([t], "sim"), f"atlas resend {kind}")
        self.atlas.record_mail([t], kind, ok, why)
        if not ok:
            raise ValueError("לא נשלח: " + str(why))
        return {"ok": True}
