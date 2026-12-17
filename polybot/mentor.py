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
- gold, bitcoin, ethereum and silver are traded through an ETF (PROXIES: GDX then, GLD since 1.512, BITX, ETHU, AGQ), long or short (a short
  sells the ETF itself). His levels are the underlying's: a trigger watches the underlying's own price (Yahoo, every
  POLL seconds while one is armed); his target (and his stop, shown) are mapped to the ETF by the ETF's beta to it
  (etf_now x exp(beta x ln(level / underlying_now)), the slope of 60 days' daily log returns, once a day);
- every trade's stop is IBKR's own trailing stop: since 1.520 (the owner, 06.12.2026) it starts at HIS stop (points, a
  price or a percent, mapped to the ETF) and trails at his distance; with no stop of his, mentor_trail_pct (5%). Since
  1.522 a trade is always mentor_size ($6,000; his "חצי" half of it), his risk's percent no longer sizes it;
- by New York's sessions: always a marketable limit (in the regular session too since 1.510: IBKR attaches a TRAIL
  LIMIT only to a limit parent), one that may fill outside the regular hours; the stop and the target active there
  too. Outside them (the night, the weekend, a holiday) a signal is "queued" and sent when the pre-market opens; a
  trigger may fire in the pre-market and after the close as in the session.

1.510 (his messages of 03-04.12.2026, and the chaos review): his cancel ("זהב ביטול שורט") cancels what of his entries
in it isn't sent yet (and ours resting unfilled at IBKR), never closing a position (that waits for the owner's yes);
each entry is a lot of its own (its own record and bracket), an add ("הוספה", "מוסיף", "מחזיר") a new one within the
caps (MAX_LOTS open, MAX_LOTS_DAY a day, mentor_max_risk_pct together), "עסקה אחרונה יש לסגור" closes the last lot only;
risk added by itself only on his full template (an entry, a STOP, a risk in RISK_RANGE), the rest waits for the owner;
the queue honours the settings and lets go an entry older than 6 hours, past his target, or 1R in his favour.

1.512 (the owner, 04.12.2026: "100% what the mentor says, as fast as possible"):
- gold through GLD (was GDX: the miners, not gold); NASDAQ (his futures) through TQQQ, long or short. Gold's and NASDAQ's
  price now is their live fund's at IBKR (GLD, QQQ) times the ratio measured at one moment (Yahoo's futures are ~10
  minutes late): a trigger and a stop are on the second's price;
- HIS stop honoured: the watchdog takes a trade out when the price stays past his stop HIS_FOR seconds (since 1.520
  only when IBKR's trailing stop is not already at it: a stop of his moved closer by the owner's yes). His stop moved ("סטופ לכניסה", "להזיז את הסטופ
  N נקודות") waits for the owner, the mail's buttons (a signed link: /m/act), and moves it on the trades he names;
- his messages not in his full template go by themselves (the owner); a message unclear, one with a question mark, a
  "not", a risk out of range waits, its buttons in the mail; an unclear one is never approved as a default long;
- no cap of lots a day (MAX_LOTS_DAY is gone); MAX_LOTS open and mentor_max_risk_pct together stay;
- the same text again is the same message only within DEDUPE seconds (was a day: his second "יש לסגור" was lost);
- an exit reads IBKR's position first (never more than is held) and an entry filled under it is closed too.
"""

import base64
import copy
import datetime as dt
import hashlib
import hmac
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
# (1.512, the owner, 04.12.2026: gold through GLD, not the miners' GDX: GDX explained 62% of gold's 5-minute moves, GLD
#  99%, and a perfect GDX copy of his gold day lost 2.1 times what he did; NASDAQ, long and short, through TQQQ)
# (1.522, the owner, 06.12.2026: "a future: the right fund for it, and stay with it"; a short sells the same fund as a long.
#  The team's mapping on 60 days of 5-minute bars: the fund that follows his future best, at the most leverage that still
#  trades over ~$100M a day: S&P SPXL (R2 0.976), Dow UDOW (0.962), Russell TNA (0.987), oil USO (1x: UCO follows the
#  curve's basket, R2 0.70-0.78))
# (1.579, the owner, 14.12.2026: "the mentor's gold, long or short: through GDX, not GLD". GLD stays only for a gold lot of
#  his we already hold in it, or his gold entry on its way in it (gold_etf): what was opened in GLD is closed in GLD)
PROXIES = {"GOLD": ("GDX", "GC=F", 1.5), "BTC": ("BITX", "BTC-USD", 2.0), "ETH": ("ETHU", "ETH-USD", 2.0),
           "SILVER": ("AGQ", "SI=F", 2.0), "NASDAQ": ("TQQQ", "NQ=F", 3.0), "SPX": ("SPXL", "ES=F", 3.0),
           "DOW": ("UDOW", "YM=F", 3.0), "RUSSELL": ("TNA", "RTY=F", 3.0), "OIL": ("USO", "CL=F", 1.0)}
# (his other names for them, in English)
PROXY_ALIAS = {"BTCUSD": "BTC", "MBT": "BTC", "XAUUSD": "GOLD", "GC": "GOLD", "MGC": "GOLD", "SI": "SILVER",
               "NQ": "NASDAQ", "MNQ": "NASDAQ", "NAS100": "NASDAQ", "US100": "NASDAQ",
               "ES": "SPX", "MES": "SPX", "SPX500": "SPX", "US500": "SPX", "SP500": "SPX", "YM": "DOW", "MYM": "DOW",
               "US30": "DOW", "RTY": "RUSSELL", "M2K": "RUSSELL", "US2000": "RUSSELL", "CL": "OIL", "MCL": "OIL",
               "WTI": "OIL", "USOIL": "OIL"}
# (1.579) A fund a proxy was traded through before, kept for the lots still in it: ETF -> (underlying, its Yahoo symbol, beta)
PROXIES_OLD = {"GLD": ("GOLD", "GC=F", 1.0)}
# (1.590, the owner 17.12.2026: "מעכשיו זהב מבוטל, לא נכנס לשום עסקה ולא שולח מייל. התעלמות מהזהב". His open gold he
#  handles by hand: the bot never touches a gold record of the mentor's again, its stops included)
OFF_INST = {"GOLD"}
OFF_WHY = "הזהב מבוטל במנטור (הבעלים, 17.12.2026): לא נכנסים, לא יוצאים, לא שולחים מייל"


def off(x):
    """(1.590) Is this signal / parse / IBKR record of the mentor's about an instrument switched off (gold)? A message
    naming several: only when every one is off."""
    etf = {v[0]: u for u, v in PROXIES.items()} | {e: v[0] for e, v in PROXIES_OLD.items()}
    names = set(x.get("symbols") or []) or ({(x.get("proxy") or {}).get("of"), x.get("underlying"), x.get("symbol")} - {None})
    got = {etf.get(n) or PROXY_ALIAS.get(n, n) for n in names}
    return bool(got) and got <= OFF_INST


def proxy_of(etf):
    """(1.579) A proxy fund's (its Yahoo underlying, its fallback beta), today's or one still held (PROXIES_OLD); None."""
    hit = next(((y, f) for e, y, f in PROXIES.values() if e == etf), None)
    if hit is None and etf in PROXIES_OLD:
        hit = PROXIES_OLD[etf][1:]
    return hit


def family(sym):
    """(1.579) The instrument a symbol stands for: a proxy fund's underlying (today's fund or one before), else itself."""
    u = next((k for k, (e, _, _) in PROXIES.items() if e == sym), None)
    if u is None and sym in PROXIES_OLD:
        u = PROXIES_OLD[sym][0]
    return u or sym


PROXY_NAMES = {"GOLD": "זהב", "BTC": "ביטקוין", "ETH": "אתריום", "SILVER": "כסף", "NASDAQ": 'נאסד"ק', "SPX": "S&P 500",
               "DOW": "דאו", "RUSSELL": "ראסל", "OIL": "נפט"}
# (1.512) An underlying's price now from a fund IBKR streams in real time (Yahoo's gold and NASDAQ futures are ~10 minutes
# late): the fund's price x the underlying's own ratio to it, measured at one moment (RATIO_EVERY)
UNDER_LIVE = {"GC=F": "GLD", "NQ=F": "QQQ", "ES=F": "SPY", "YM=F": "DIA", "RTY=F": "IWM", "CL=F": "USO"}
# (1.527) His gold is spot (the CFD his platform shows), not the futures: GC=F is CARRY over it (the 08-09.12.2026 messages
# fit 0.586-0.639%: 08.12 "טריגר 3804 לא נתפס, הגענו עד 3802" while GC=F's high was 3826.3; 07.12's 3784 trigger filled;
# 07.12 his STOP at 3804 untouched while GC=F/1.0058 touched it). His price = the future's / (1 + CARRY). Fitted on
# GC=F as Yahoo quoted it on 07-09.12.2026: the February 2027 contract (GCG27, the most active since late November; the
# December contract, days from its expiry, carries ~0), ~2.3 months out (0.64% is ~3.4% a year). Yahoo moves GC=F to
# April around late January: the carry then about doubles, fit it again (carry_watch() says when the measured carry
# drifts). The other futures: no evidence yet, none.
CARRY = {"GC=F": 0.0064}
CARRY_DRIFT = 0.0025  # (1.527) GC=F over its live fund (GLD) this much off its first measure: the carry moved (a roll), said


def under0(rec, ysym=None):
    """(1.527, the chaos review) An underlying's price kept on a record ({"under", "basis"}: a lot's proxy, a signal's
    ref) on his basis: one from before the carry (no "basis": GC=F's own price) converted when read. His levels (stop,
    target) were always his own numbers: never converted."""
    if not rec or not rec.get("under"):
        return None
    if rec.get("basis") == "his":
        return rec["under"]
    return his_px(ysym or rec.get("symbol"), rec["under"])


def his_px(ysym, price):
    """(1.527) An underlying's price on his basis (gold's spot from GC=F)."""
    return price / (1 + CARRY.get(ysym, 0.0)) if price else price


# A measured beta is kept within these (a daily close's hour differs between the ETF and its underlying, crypto's
# especially, which pulls the slope down; the three 2x funds are 2x by construction, GDX's is the miners' own)
BETA_BOUNDS = {"GDX": (0.8, 3.0), "GLD": (0.8, 1.2), "BITX": (1.5, 2.5), "ETHU": (1.5, 2.5), "AGQ": (1.5, 2.5),
               "TQQQ": (2.5, 3.3), "SPXL": (2.5, 3.3), "UDOW": (2.5, 3.3), "TNA": (2.5, 3.3), "USO": (0.9, 1.1)}

# Futures and crypto he trades in his futures channel: recognised; the four above traded through their ETF, the rest not
# yet (the indices, oil).
ASSETS = {"ביטקוין": "BTC", "ביטקויין": "BTC", "ביטכוין": "BTC", "אתריום": "ETH", "את'ריום": "ETH", "זהב": "GOLD",
          "כסף מתכת": "SILVER", "נסדק": "NASDAQ", "נאסדק": "NASDAQ", "נאסדאק": "NASDAQ", 'נאסד"ק': "NASDAQ", "נסדאק": "NASDAQ",
          "אס אנד פי": "SPX", "אסנדפי": "SPX", "אס אנד פי 500": "SPX", "דאו": "DOW", "דאו ג'ונס": "DOW", "ראסל": "RUSSELL",
          "נפט": "OIL"}
LATIN_ASSETS = {"BITCOIN": "BTC", "ETHEREUM": "ETH"}
# (1.588) Only his long names (6 letters and more) are matched with a letter wrong: a short word is too near too many others
FUZZY = {w: sym for w, sym in ASSETS.items() if " " not in w and len(w.replace("'", "").replace('"', "")) >= 6}
FUZZY_NOT = {"אתריהם", "אתריים", "אטריום"}  # (real words one letter from a name: the chaos review's scan, 16.12.2026)


def _within_one(a, b):
    """a and b differ by at most one letter: one changed, one missing or one extra."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        return sum(x != y for x, y in zip(a, b)) == 1
    if la > lb:
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1:]


def fuzzy_asset(word):
    """(1.588) A Hebrew word that is one of his long asset names with one letter off (his prefixes "ו", "ב", "ה", "ל", "מ",
    "ש", "כ" allowed): its symbol, when exactly one asset is that near; else None. An exact name is tickers()'s own."""
    w = word.strip("'\"")
    for cut in range(0, 4):
        if cut and (len(w) <= cut or w[cut - 1] not in "ובהלמשכ"):
            break
        rest = w[cut:]
        if rest in FUZZY_NOT:
            return None
        if len(rest) < 6:  # ("אתרים", sites, is one letter from "אתריום")
            break
        near = {sym for name, sym in FUZZY.items() if _within_one(rest, name)}
        if len(near) == 1:
            return near.pop()
    return None


FUTURES = {"BTC", "ETH", "GOLD", "SILVER", "NASDAQ", "SPX", "DOW", "RUSSELL", "OIL", "ES", "MES", "NQ", "MNQ", "YM",
           "MYM", "RTY", "M2K", "GC", "MGC", "SI", "CL", "MCL", "MBT", "XAUUSD", "BTCUSD", "US30", "NAS100", "SPX500",
           "US500", "US2000", "SP500"}
NOT_TICKERS = {"STOP", "TP", "SL", "EVERYONE", "HERE", "ATH", "ATL", "EMA", "SMA", "MA", "VWAP", "RSI", "MACD", "ATR",
               "AM", "PM", "OK", "LOL", "THE", "AND", "OR", "IF", "IN", "OUT", "LONG", "SHORT", "BUY", "SELL", "RISK",
               "TARGET", "ENTRY", "USD", "NYSE", "SEC", "FOMC", "CPI", "PPI", "FED", "ETF", "IPO", "CEO", "AI", "TPS",
               "RR", "R", "BE", "TO", "AT", "HOD", "LOD", "PT"}
NUM = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
SIZES = (("שני שליש", 2 / 3), ("כמות כפולה", 2.0), ("כפולה", 2.0), ("כמות מלאה", 1.0), ("מלאה", 1.0),
         ("חצי", 0.5), ("שליש", 1 / 3), ("שלי ש", 1 / 3), ("רבע", 0.25), ("כמות קטנה", 0.25), ("כמות קטן", 0.25))
# (1.527: "סיכון קטן סטופ קצר", 07.12.2026, was sized a quarter: a size word counts only bound to "כמות")
INFO = re.compile(r"למעקב|ראיתם|מחזיק רק|כרגע מחזיק|שימו לב|על הפרק|התרחיש היחיד|חשוב לציין|לא המלצה|ללמידה")
EXIT = re.compile(r"אסגור|סוגר|סגרתי|יצאתי|יוצא מ|אצא|יציאה מלאה|מוכר הכל|מכרתי הכל|מימשתי הכל|מממש הכל|אממש הכל|סגירה מלאה"
                  # (1.510: "יש לסגור"; never "לסגור מעל 240", a candle's close)
                  r"|לסגור(?!\s*(?:מעל|מתחת|יום|שבוע|נר))|סגירת (?:ה)?(?:עסקה|עסקאות|פוזיציה)")
REDUCE = re.compile(r"מפחית|הפחתתי|אפחית|מוריד כמות|הורדתי|מקטין|הקטנתי|צמצמתי|מצמצם|מימשתי|מממש|אממש|מימוש חלקי|לקחתי רווח")
ENTER = re.compile(r"נכנסתי|אכנס|נכנס|בפנים|כניסה|קניתי|קונה|אקנה|הוספתי|מוסיף|אוסיף|לונג|שורט|כמות")
ABOVE = re.compile(r"(?:מעל|פריצה של|פריצת|אם יפרוץ את|אם יפרוץ|אם תפרוץ|מעבר ל)\s*ל?-?\s*\$?" + NUM)
BELOW = re.compile(r"(?:מתחת|אם לא תחזיק|אם לא יחזיק|שבירה של|שבירת|אם ישבור|אם תשבור|אם ירד מתחת|אם תרד מתחת)\s*ל?-?\s*\$?" + NUM)
STOP = re.compile(r"(?:\bSTOP\b|\bSL\b|סטופ)\s*:?\s*-?\s*" + NUM + r"\s*(נקודות|נק'?|%|אחוז(?:ים)?)?", re.I)
TP = re.compile(r"(?:\bTP\d?\b|טייק(?: פרופיט)?|יעד)\s*:?\s*-?\s*" + NUM + r"\s*(נקודות|נק'?|%|אחוז(?:ים)?)?", re.I)
# (the label and its number may be on lines of their own: "סטופ\n144"; and his risk with no % sign: "סיכון 0.25 מהתיק",
#  1.496. \s takes the line breaks)
# (1.510, his signals of 03-04.12.2026: "סיכון 0.15 אחוז מהתיק", "סיכון 0. 1 אחוז מהתיק": the word for percent, a space
#  in the number, a decimal comma. Until then his risk was never read and every one of his trades was sized as a full one)
RNUM = r"(\d+(?:[ \t]?[.,][ \t]?\d+)?)"
RISK = re.compile(r"סיכון\s*(?:של\s*)?%?\s*" + RNUM + r"\s*(?:%|אחוז|מהתיק|מהחשבון)|" + RNUM
                  + r"\s*(?:%|אחוז(?:ים)?)\s*(?:מהתיק|מהחשבון)")
# (1.510) His cancel of an entry ("זהב ביטול שורט"): what of it isn't sent yet is cancelled; "ביטול הסטופ" is not one.
CANCEL = re.compile(r"(?<![א-ת])ו?(?:ביטול|מבטל|מבטלים|לבטל|ביטלתי|נבטל|אבטל)(?![א-ת])")
CANCEL_LEG = re.compile(r"(?:ביטול|מבטל|מבטלים|לבטל|ביטלתי|נבטל|אבטל)\s+(?:את\s+)?(?:ה)?(?:סטופ|STOP|SL|יעד|TP|טייק)", re.I)
# (an exit or a cancel said in the negative is none: "לא סוגר עדיין", "אין צורך לבטל": it waits for the owner)
NEG = re.compile(r"(?<![א-ת])(?:לא|אל|אין)\s+(?:צורך\s+)?(?:לבטל|ביטול|מבטל|לסגור|לצאת|אסגור|סוגר|נסגור|אצא|יוצא|מוכר)")
# (1.510) An add ("שורט, הוספה", "מוסיף עוד", "מחזיר"): a lot of its own beside the ones held, never "already in"
ADD = re.compile(r"הוספה|מוסיף|אוסיף|הוספתי|נוסיף|מחזיר|אחזיר|החזרתי")
# (1.510) "עסקה אחרונה יש לסגור": his last trade (lot) only
LAST = re.compile(r"(?:ה)?(?:עסקה|עסקת|כניסה|הוספה|פוזיציה)\s+(?:ה)?אחרונה")
# (a cancel is his only next to a side or a trade word, or in a short line: "ביטול המכסים" in his news is none)
TRADE = re.compile(r"עסק|כניסה|הוספה|פוזיציה|הזמנה|איתות|טרייד|שורט|לונג")
# (1.510, the chaos review: what adds risk and goes by itself is his full template only; these wait for the owner)
NEG_SIDE = re.compile(r"(?<![א-ת])(?:לא|אל)\s+(?:ל|ב)?(?:שורט|לונג|להיכנס|נכנס|אכנס|לקנות|קונה)")
NEG_SAID = re.compile(r"(?<![א-ת])ו?(?:לא|אל)\s+(?:ל|ב)?(?:שורט|לונג)")  # (the side he negates is not his: 1.520)
# (1.520, the chaos review of 06.12.2026: "זהב לונג, מי שבשורט שיצא" was a GLD short. His side is a word of its own, "שורט" /
#  "לונג"; "בשורט", "שבשורט", "הלונגים" are about others' or past trades, never his order. Both of his: the owner's)
SIDE_SHORT = re.compile(r"(?<![א-ת])[ול]?שורט(?![א-ת])")
SIDE_LONG = re.compile(r"(?<![א-ת])[ול]?לונג(?![א-ת])")
SIDE_OTHER = re.compile(r"[א-ת]+(?:שורט|לונג)[א-ת]*|(?:שורט|לונג)[א-ת]+")
STOP_MOVE = re.compile(r"סטופ לכניסה|STOP\S*\s+ל?כניסה|סטופים\s+ל?כניסה|מזיז|מצמצם|ברייק ?איבן|נקודת הכניסה"
                       # (1.510: "זהב יש לעדכן סטופ ל 10 נקודות מהכניסה", 04.12.2026, was read as a full-size long)
                       r"|(?:לעדכן|עדכון|מעדכן|נעדכן|עדכנו|עדכנתי|להזיז|הזזת|הזיזו)\s+(?:את\s+)?(?:ה)?(?:סטופ|STOP|SL)"
                       # (1.522, the chaos review: "ראסל סטופ ל 5 נקודות מעל הכניסה" was a new long)
                       r"|(?:סטופ|STOP|SL)\S*\s*(?:ל\s*)?-?\s*\d[\d.,]*\s*(?:נקודות|נק'?)\s*(?:מעל|מתחת\s*ל?|מ)\s*(?:ל?מחיר\s+)?ה?כניסה",
                       re.I)
# (1.522) A stop moved that is not an order of his: a question, a "not", for whoever wants it
# (1.591: his "אפשר להזיז את הסטופ" is his order, as "אפשר לסגור"; "אי אפשר" is not)
MOVE_NOT = re.compile(r"\?|(?<![א-ת])ו?(?:לא|אל|אין|אי)\s|מי\s+ש|רשות|(?<![א-ת])היה(?![א-ת])|או\s+להשאיר|אבל\s+אני|בעיקרון|לא\s+בטוח")
# (1.512) His stop moved: by how many points, from his entry, and which of his trades
MOVE_PTS = re.compile(r"(\d+(?:\.\d+)?)\s*(?:נקודות|נק'?)")
BREAKEVEN = re.compile(r"ל?כניסה|ברייק ?איבן|נקודת הכניסה|מחיר הכניסה", re.I)
FIRST = re.compile(r"(?:(\d+)\s+)?(?:ה)?(?:עסקאות|עסקה|עסקת|כניסות|כניסה)\s+(?:ה)?ראשונ(?:ות|ה)")
TRUNCATED = 495  # (characters: the relay phone's notification may have cut a longer one)
RISK_RANGE = (0.05, 0.5)  # (% of the account: a risk he names outside it is taken for a misreading, and waits)
NO_SYMBOL = "אין סימבול בהודעה: מחכה לתיקון שלו"
UNSENT = ("queued", "armed", "waiting", "go")  # (a signal not at IBKR yet)
# (1.516, the owner's yes, 06.12.2026) His post announcing a video or a live session: "סרטון ממוקד נטו על ביטקוין..." of
# 06.12 14:03 was "unclear" BITX, and its mail carried "כניסה לונג / כניסה שורט". With no template, no action word and no
# number of a trade it is information. (Read on the raw text: the links are taken out of it before parsing.)
VIDEO = re.compile(r"youtu\.?be|youtube\.com|zoom\.us|(?<![א-ת])(?:ו|ה|ב|ל|ש)?(?:סרטון|סרטונים|סרטוני|לייב|זום|וובינר|שידור חי)(?![א-ת])",
                   re.I)


def _num(s):
    return float(s.replace(",", ""))


def _rnum(s):
    """His risk's number: "0. 1" and "0,1" are 0.1."""
    return float(re.sub(r"[ \t]", "", s).replace(",", "."))


def _clean(text):
    text = re.sub(r"https?://\S+", " ", text or "").replace("\u05f4", '"').replace("\u05f3", "'")
    text = re.sub(r"<[@#:][^>]*>|@everyone|@here|@\w+", " ", text)
    return text


def tickers(text):
    """The stocks (and the futures he names in Hebrew) a message names, in order. A ticker of one or two
    letters counts only in capitals (his "be" is a word as often as Bloom Energy)."""
    out = []
    text = re.sub(r"(?<![א-ת])ו?ודאו(?![א-ת])", " ", text)  # ("ודאו שיש לכם סטופ": make sure, never the Dow; 1.520)
    for word, sym in ASSETS.items():
        # (1.520: a word of its own, with his prefixes ("בזהב", "והנסדק"); "נפטרתי" is no oil, "דאון" no Dow)
        m = re.search(r"(?<![א-ת])[ובהלמשכ]{0,3}" + re.escape(word) + r"(?![א-ת])", text)
        if m:
            out.append((m.start(), sym))
    # (1.588, the owner 16.12.2026: "BITCOIN יש לעדכן STOP" and "ביטקןין לונג" were clear to a person and read as no asset.
    #  His names in English letters, and a long Hebrew name with one letter wrong, missing or extra)
    for m in re.finditer(r"(?<![A-Za-z])(BITCOIN|ETHEREUM)(?![A-Za-z])", text, re.I):
        out.append((m.start(), LATIN_ASSETS[m.group(1).upper()]))
    for m in re.finditer(r"[א-ת'\"]+", text):  # (always: "BITCOIN ואתריון" is two assets, never bitcoin alone)
        sym = fuzzy_asset(m.group(0))
        if sym:
            out.append((m.start(), sym))
    # (1.520: a name with digits is one name, "NAS100" never the stock NAS, "US30" never US; "S&P" never S and P)
    for m in re.finditer(r"(?<![A-Za-z0-9])(M2K|US30|US100|US500|US2000|NAS100|SPX500|SP500)(?![A-Za-z0-9])", text, re.I):
        out.append((m.start(), m.group(1).upper()))
    for m in re.finditer(r"(?<![A-Za-z])S\s?&\s?P(?![A-Za-z])", text, re.I):
        out.append((m.start(), "SPX"))
    for m in re.finditer(r"(?<![A-Za-z0-9$&])\$?([A-Za-z]{1,5})(?![A-Za-z0-9&])", text):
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
    # (1.512: "מזכיר בעוד חצי שעה" is a time, not half a size)
    text = re.sub(r"(?:חצי|רבע|שליש)\s*(?:ה)?(?:שעה|דקה|דקות|יום)", " ", text)
    for word, f in SIZES:
        if word in text:
            return f
    return None


# ---------- 1.527: his vocabulary in every form (the owner, 09.12.2026: "understand exactly what he says, do it at once") ----------
# The replay of his 46 messages (03-08.12.2026) and 60 phrasings of the chaos review: "שורט נסדק יש לצמצם חצי" was a NEW TQQQ
# short, "לימיט למכירה ... 49850" a BITX short at once, "טריגר לכניסה / 3784" an entry at once. Read here: every exit /
# reduce verb in its forms (present, past, future, the infinitive after "יש ל", the plural), pending orders armed, the
# scope of his lots ("עסקה לונג אחרונה", "2 עסקאות", "שבתוך הכסף משבוע שעבר", "שנכנסה בטריגר"), a negation only right
# before its verb, the instrument from his first line that names one, and what isn't understood said so ("unclear").
HB, HE = r"(?<![א-ת])", r"(?![א-ת])"
_NOT_DAY = r"(?!\s+(?:את\s+)?(?:ה)?(?:יום|שבוע|נר|חודש|שנה|רבעון|מעל|מתחת|גאפ|פער))"  # ("נסגור את יום המסחר": a day's close)
CLOSE_W = re.compile(
    HB + r"[וש]?(?:(?:סוגר|סוגרת|סוגרים|סגרתי|סגרנו|אסגור|נסגור|לסגור|לסגר|סגרו|תסגרו|תסגור)" + _NOT_DAY
    + r"|(?:יוצא|יוצאת|יוצאים|יצאתי|יצאנו|נצא|אצא|צאו|לצאת|תצאו)(?=\s+מ(?:ה)?(?:עסק|פוזיצ|לונג|שורט|חצי|הכל|כל|שליש|רבע)|\s*[,.!:]|\s*$)"
    + r"|סגירה (?:של|מלאה)|סגירת (?:ה)?(?:עסקה|עסקאות|פוזיציה|פוזיציות)|יציאה מלאה|מוכר הכל|מכרתי הכל|החוצה)" + HE)
PART_W = re.compile(
    HB + r"[וש]?(?:מממש|ממשים|מממשים|מימשתי|מימשנו|אממש|נממש|לממש|ממשו|מימוש"
    + r"|(?:מצמצם|מצמצמים|צמצמתי|צמצמנו|לצמצם|נצמצם|צמצמו)(?!\s+(?:שם\s+)?(?:את\s+)?(?:ה)?סיכון)"  # ("נצמצם שם סיכון": his stop)
    + r"|מפחית|מפחיתים|הפחתתי|הפחתנו|להפחית|נפחית|אפחית|הפחיתו|מקטין|מקטינים|הקטנתי|להקטין|נקטין|הורדתי"
    + r"|(?:מוריד|מורידים|להוריד|נוריד)(?!\s+(?:את\s+)?(?:ה)?(?:סטופ|STOP|SL|יעד|טייק|TP|סיכון))"
    + r"|לחתוך|חותך|חותכים|חתכתי|נחתוך|(?:לקחת|לוקח|לוקחים|לקחתי|ניקח|קחו)\s+רווח|(?:מקבע|מקבעים|לקבע|קיבעתי|נקבע)\s+רווח"
    + r"|מימוש חלקי)" + HE, re.I)
ADD_W = re.compile(HB + r"[וש]?(?:הוספה|מוסיף|מוסיפים|אוסיף|הוספתי|נוסיף|להוסיף|מחזיר|מחזירים|אחזיר|החזרתי|להחזיר|מחזק|מחזקים|לחזק|חיזוק)" + HE)
FLIP_W = re.compile(HB + r"[וש]?(?:הופך|הופכים|להפוך|היפוך|(?:עוברים|עובר|נעבור|לעבור)\s+ל(?:ה)?(?:לונג|שורט))" + HE)
CANCEL_W = re.compile(HB + r"[וש]?(?:ביטול|מבטל|מבטלים|לבטל|ביטלתי|נבטל|אבטל|בוטל|בוטלה|בטלו)" + HE)
# (his stop moved: a verb with the word, the word with "ל/ב/על" and a level or his entry, his correction)
STOP_W = r"(?:סטופ|סטופים|STOP\S*|SL)"
STOP_V = re.compile(
    HB + r"[וש]?(?:לעדכן|עדכון|מעדכן|מעדכנים|נעדכן|עדכנו|עדכנתי|עודכן|להזיז|מזיז|מזיזים|הזזת|הזיזו|תזיזו|להעלות|מעלה|מעלים"
    + r"|להוריד|מוריד|מורידים|להדק|מהדק|מהדקים|לשים|שמים|נשים|להציב|מציבים)\s+(?:את\s+)?(?:ה)?" + STOP_W
    + r"|" + STOP_W + r"\s*(?:לכל העסקאות\s*|בכל העסקאות\s*)?(?:ל|ב|על|מתחת ל|מעל ל)\s*-?\s*\d"
    + r"|" + STOP_W + r"\s+ל?כניסה|סטופ לכניסה|ברייק ?איבן|נקודת הכניסה"
    + r"|" + STOP_W + r"\s+\d+(?:\.\d+)?\s*(?:נקודות|נק'?)\s*(?:מעל|מתחת|מה?כניסה|ב?רווח|ב?הפסד)"
    + r"|הכוונה הייתה ל?סטופ|הסטופ (?:הוא|הנכון)|תיקון\s*:?.{0,20}סטופ", re.I)
STOP_FIX = re.compile(r"(?:הכוונה הייתה ל?(?:סטופ|STOP)\s*(?:ב|של|ל)?|(?:ה)?(?:סטופ|STOP) (?:הוא|הנכון(?: הוא)?))\s*-?\s*" + NUM, re.I)
# (1.527, the chaos review: "סטופ ב 2 העסקאות הראשונות ל 3790": "2" counts his lots, never a level; the scope's words
#  may stand between his stop word and its level)
LOTS_W = r"(?:ה)?(?:עסקאות|עסקה|עסקת|פוזיציות|פוזיציה|כניסות|כניסה)"
SCOPE_PH = (r"(?:(?:ב|של|ל|על)\s*)?(?:כל\s+)?(?:\d{1,2}\s+)?" + LOTS_W
            + r"(?:\s+(?:ה)?(?:ראשונות|ראשונה|אחרונות|אחרונה|הקודמות|הקודמת|לונג|שורט|הפתוחות|הפתוחה))*")
STOP_LEVEL = re.compile(STOP_W + r"\s*(?:" + SCOPE_PH + r"\s*)?(?:ל|ב|על|מתחת ל|מעל ל)\s*-?\s*" + NUM
                        + r"(?!\s*(?:נקודות|נק'?|%|אחוז|" + LOTS_W + r"))", re.I)
TP_SET = re.compile(r"(?:לעדכן|עדכון|מעדכן|נעדכן|להזיז|מזיז|להעלות|מעלה|מעלים|להוריד|מוריד|מורידים)\s+(?:את\s+)?(?:ה)?"
                    r"(?:יעד|טייק(?: פרופיט)?|TP)\s*(?:ל|ב)?\s*-?\s*" + NUM, re.I)
TP_OFF = re.compile(r"(?:ביטול|מבטל|מבטלים|לבטל|בוטל)\s+(?:את\s+)?(?:ה)?(?:יעד|טייק|TP)", re.I)
TRIG_MOVE = re.compile(r"(?:ה)?טריגר\s+(?:הוזז|זז|מוזז|עודכן|עובר)\s*(?:ל|ב)?\s*-?\s*" + NUM
                       + r"|(?:להזיז|מזיז|מעדכן|לעדכן|מזיזים)\s+(?:את\s+)?(?:ה)?טריגר\s*(?:ל|ב)?\s*-?\s*" + NUM)
NOT_CAUGHT = re.compile(r"לא\s+(?:נתפס|נתפסה|התמלא|התמלאה|הופעל)")
# (1.527, the chaos review: "אם הסטופ נתפס, נכנס שוב", "לבטל אם לא נתפס": a condition, never a fact of now)
COND = re.compile(r"(?<![א-ת])(?:ו?אם|במידה\s*ו|במקרה\s*ש|ברגע\s*ש|כשה?(?:סטופ|STOP))", re.I)
COND_LINE = re.compile(r"[^\n]*(?<![א-ת])(?:ו?אם|במידה\s*ו|במקרה\s*ש)\s[^\n]*")
# (1.529, the owner's yes: his template's plan / report words ("נממש בדרך", "ביעד הראשון נממש חצי", "מימשנו", "סגרתי")
#  never make it not understood: the template enters. First person's future ("נ...") and past ("...תי" / "...נו"))
PLAN_W = re.compile(r"^[וש]?(?:נ(?:ממש|סגור|צמצם|קבע|חתוך|יקח|צא|וריד|פחית|קטין)|(?:מימש|סגר|יצא|צמצמ|הפחת|הקטנ|חתכ|לקח|קיבע|הורד)(?:נו|תי))")
# (1.530: his report of yesterday / before ("ביטקוין סגרתי אתמול"): information; "הייתי סוגר": what he would do, not understood)
PAST_W = re.compile(r"^[וש]?(?:מימש|סגר|יצא|צמצמ|הפחת|הקטנ|חתכ|לקח|קיבע|הורד)(?:נו|תי)")
HYPO = re.compile(r"(?<![א-ת])(?:הייתי|הייתם|היינו)(?![א-ת])")
# (1.530, the chaos review of the splitter: an exit / a reduce that keeps some ("הכל חוץ מזהב", "מלבד", "בלי"), with a
#  condition and no price of it, both sides, a question: not understood, mailed, never done)
EXCLUDE = re.compile(r"(?<![א-ת])(?:חוץ\s*מ|מלבד)")
WITHOUT = re.compile(r"(?<![א-ת])בלי\s+(?:את\s+)?(\S+)")  # ("בלי הזהב", "בלי העסקה האחרונה": kept; "בלי לחכות": not)
COND_X = re.compile(r"(?<![א-ת])(?:ו?אם|רק\s+אם|במידה(?:\s*ו)?|במקרה\s*ש|ברגע\s*ש|בתנאי\s*ש)")
ASK = re.compile(r"\?|(?<![א-ת])האם(?![א-ת])")
# (1.530, the chaos review of 1.530: his words in the exit's own clause only. A side kept ("הלונג נשאר", "ולחכות
#  ללונג", "השוק הפך ללונג") is not the one closed; "גם לונג וגם שורט" is all; "אם תרצו" is his permission, never a
#  condition; "לא ברור אם" a doubt, never a condition)
KEEP_W = re.compile(HB + r"ו?(?:נשאר|נשארים|נשארת|נשארות|ממשיך|ממשיכים|מחזיק|מחזיקים|לחכות|נחכה|מחכים|נמתין|ממתינים|הפך|הופך|"
                    r"התהפך|עוברים|עובר|נעבור)" + HE)
BOTH_W = re.compile(r"(?<![א-ת])גם\s+\S*(?:לונג|שורט)\S*\s+ו?גם\s+\S*(?:לונג|שורט)|(?<![א-ת])(?:ב|את\s+)?שני\s+ה?(?:צדדים|כיוונים)")
COND_FREE = re.compile(r"(?:לא\s+ברור|לא\s+ידוע|לא\s+יודע(?:ים)?|לא\s+בטוח(?:ים)?|השאלה|תלוי)\s*$")
COND_OPT = re.compile(r"^\s*(?:ו?אם|במידה\s*ו?)\s+(?:תרצו|תרצה|רוצים|בא\s+לכם|מתאים\s+לכם|אתם\s+רוצים)")
# (1.532: "זהב יש לסגור, מפרסם טריגר לכניסה לשורט": the side of an entry he announces, never the exit's)
ENTRY_CL = re.compile(HB + r"[ול]?(?:כניסה|לכניסה|טריגר|טריגרים|מפרסם|מפרסמים|נפרסם|אפרסם|יפורסם|נכנסים|ניכנס|נכנס|אכנס|"
                      r"להיכנס|לימיט|מחפש|מחפשים|נחפש|נחפש|סטאפ|נבנה|בונים|הזדמנות|לפתוח|נפתח|פותחים)" + HE)
CLAUSE_END = re.compile(r"\n|(?<!\d)[.,;!?:]|[.,;!?:](?!\d)")
SENT_END = re.compile(r"\n|(?<!\d)[.;!?]|[.;!?](?!\d)")
ALL_SAID = re.compile(r"(?<![א-ת])(?:ב|ל|את\s+)?(?:(?:כל|שתי|שלוש)\s+(?:ה)?(?:עסקאות|פוזיציות|כניסות)|כולן|כולם|שתיהן|שלושתן)(?![א-ת])")
STOPPED = re.compile(r"(?:ה)?(?:סטופ|STOP)\S*\s+(?:שלנו\s+|שלי\s+)?(?:נתפס|נלקח|הופעל)|נתפסנו בסטופ|יצאנו בסטופ|חטפנו סטופ|"
                     r"נסגר(?:ה|ו)? ב(?:ה)?סטופ|נעצר(?:ה)? ב(?:ה)?סטופ", re.I)
# (for whoever wants it, or a re-confirmation, or what he holds: never an order of his)
OPTIONAL = re.compile(r"מי ש(?:רוצה|מעוניין|לא נכנס|לא הספיק)|למי ש(?:רוצה|מעוניין)|(?<![א-ת])(?:עדיין )?בתוקף(?![א-ת])")
PASSIVE = re.compile(r"(?<![א-ת])ו?(?:מחזיקים|מחזיק את|נשאר(?:ים)? עם|אני נשאר|נשארים ב|עדיין ב(?:לונג|שורט))(?![א-ת])")
# (a negation right before its verb: "לא סוגרים עדיין", "אל תזיזו", "אין צורך לבטל"; never "לא הספקתי" before "סגרתי")
NEG_ANY = re.compile(r"(?<![א-ת])ו?(?:לא|אל|אין)\s+(?:צורך\s+)?(?:עדיין\s+)?(?:כרגע\s+)?")
SIDE_ANY_S = re.compile(r"(?<![א-ת])[ולבמהש]{0,3}שורט(?:ים)?(?![א-ת])")
SIDE_ANY_L = re.compile(r"(?<![א-ת])[ולבמהש]{0,3}לונג(?:ים)?(?![א-ת])")
LAST_S = re.compile(r"(?:ה)?(?:עסקה|עסקת|כניסה|הוספה|תוספת|פוזיציה)\s+(?:(?:ה)?(?:לונג|שורט)\s+)?(?:ה)?אחרונה|"
                    r"(?<![א-ת])(?:את\s+|מ)ה?אחרונה(?![א-ת])|"  # (1.532: "חצי מהעסקה האחרונה", "חצי מהאחרונה", "את האחרונה")
                    r"(?<![א-ת])(?:מ|ב|את\s+)?(?:ה)?(?:לונג|שורט)\s+(?:ה)?אחרון(?![א-ת])")  # (1.530: "שורט אחרון")
# (1.532, the owner: "the system must count and know which of his orders he means". His first N: "2 העסקאות הראשונות",
#  "הלונג הראשון", "את הראשונה (ששלחתי)", "מהראשונה"; his last N: "2 העסקאות האחרונות", "2 האחרונות", "2 הלונגים
#  האחרונים"; N lots said with no first / last: exactly that many open, else not understood; a number in words as digits)
FIRST_S = re.compile(r"(?:(\d+)\s+)?(?:ה)?(?:עסקאות|עסקה|עסקת|כניסות|כניסה|פוזיציות|פוזיציה|לונגים|שורטים|לונג|שורט)\s+"
                     r"(?:(?:ה)?(?:לונג|שורט)\s+)?(?:ה)?(?:ראשונות|ראשונה|ראשונים|ראשון)(?![א-ת])|"
                     r"(?<![א-ת])(?:(\d+)\s+|את\s+|מ)הראשונ(?:ה|ות)(?![א-ת])")
LASTN_S = re.compile(r"(?<![\d.,])(\d{1,2})\s+(?:(?:ה)?(?:עסקאות|כניסות|פוזיציות|לונגים|שורטים)\s+(?:(?:ה)?(?:לונג|שורט)\s+)?)?"
                     r"(?:ה)?אחרונ(?:ות|ים)(?![א-ת])")
COUNT_S = re.compile(r"(?<![\d.,])(\d{1,2})\s+(?:ה)?(?:עסקאות|פוזיציות|כניסות)(?!\s+(?:ה)?ראשונ)|"
                     r"(?<![\d.,])(1)\s+(?:ה)?(?:עסקה|כניסה|פוזיציה)(?![א-ת])|"
                     r"(?<![א-ת])(?:מ|ב)?(?:ה)?(?:עסקה|כניסה|פוזיציה)\s+(?:(?:ה)?(?:לונג|שורט)\s+)?(אחת)(?![א-ת])")
NUM_W = (("שתי|שתיים|שני|שניים", "2"), ("שלוש|שלושה", "3"), ("ארבע|ארבעה", "4"), ("חמש|חמישה", "5"))
NUM_AT = r"(?=\s+(?:ה)?(?:עסקאות|כניסות|פוזיציות|לונגים|שורטים|אחרונות|ראשונות|אחרונים|ראשונים)(?![א-ת]))"
ADDS = re.compile(r"(?<![א-ת])(?:ו?את\s+|ו?מ)?ה(?:הוספה|תוספת|הוספות|תוספות)(?![א-ת])|(?<![א-ת])ב(?:הוספה|תוספת)(?![א-ת])|"
                  r"(?<![א-ת])(?:ה)?(?:הוספה|תוספת)\s+(?:ה)?אחרונה")
ONE_W = re.compile(r"(?<![א-ת])(?:ה|את ה|מה|מ|ב|בה)?(?:עסקה|עסקת|כניסה|פוזיציה|הוספה|תוספת)(?![א-ת])")
MANY_W = re.compile(r"עסקאות|כניסות|פוזיציות|הוספות|תוספות|לונגים|שורטים|(?<![א-ת])[במלו]?(?:כל|כולן|כולם|הכל)(?![א-ת])")
# (1.532: a lot named in a way not read: "הלפני אחרונה", "השנייה", "המקורית", "הקודמת", "הישנות", "של הבוקר / היום":
#  not understood, mailed only, never a guess)
LOT_NOUN = r"(?:[בלמוש])?(?:ה)?(?:עסקה|עסקת|עסקאות|כניסה|כניסות|פוזיציה|פוזיציות|לונג|שורט|לונגים|שורטים|הוספה|תוספת)"
UNSURE_LOT = re.compile(r"(?:(?<![א-ת])" + LOT_NOUN + r"\s+(?:ה)?|(?<![א-ת])(?:ו?את\s+|ו?מ|ו?ב)ה)"
                        r"(?:לפני\s*(?:ה)?אחרונ\S*|שנייה|שניה|שני|שלישית|שלישי|רביעית|אמצעית|מקורית|מקורי|ישנה|ישנות|ישנים|"
                        r"ותיקה|ותיקות|קודמת|קודמות|קודם)(?![א-ת])|לפני\s*(?:ה)?אחרונ|"
                        r"(?<![א-ת])" + LOT_NOUN + r"\s+(?:של\s+|מ)?ה?(?:בוקר|היום|ערב|הערב|לילה|הלילה)(?![א-ת])")
ORDINAL = re.compile(r"(?<![א-ת])(?:את\s+|מ|ב)?(?:ה)?(?:אחרונה|אחרונות|אחרונים|אחרון|ראשונה|ראשונות|ראשונים|ראשון)(?![א-ת])")
ORD_FREE = re.compile(r"(?:יעד|ביעד|היעד|טייק|נר|הנר|בנר|שבוע|בשבוע|השבוע|יום|ביום|היום|שעה|בשעה|השעה|דקה|בדקה|פעם|בפעם|הפעם|"
                      r"סשן|בסשן|הסשן|חודש|בחודש|ההודעה|בהודעה|הודעה|משפט|תקופה|בתקופה|זמן|בזמן|ימים|בימים|הימים|שבועות|"
                      r"בשבועות|דקות|בדקות|שעות|בשעות|ירידה|העלייה|עלייה|הירידה|גל|הגל|טריגר|הטריגר)\s+$")
IN_PROFIT = re.compile(r"בתוך הכסף|שבתוך הכסף|שברווח|עמוק בכסף|שנמצאות ברווח|שבכסף(?![א-ת])")
LOSERS = re.compile(r"שבהפסד|המפסידות|המפסידים|שנמצאות בהפסד|ה?רווחיות נשארות")
BEFORE_WEEK = re.compile(r"מ?(?:ה)?שבוע שעבר|מלפני השבוע")
YESTERDAY = re.compile(r"(?<![א-ת])(?:ש?נכנס(?:ה|ו)? |מ)?אתמול(?![א-ת])")
VIA_TRIG = re.compile(r"שנכנס(?:ה|ו)?\s+ב(?:ה)?טריגר|(?:עסקת|של) ה?טריגר")
PREV_MSG = re.compile(r"ההודעה הקודמת\s+(?:לא רלוונטית|מבוטלת|בטלה)|לבטל את ההודעה הקודמת")
SIDE_FIX = re.compile(r"הכוונה ל(?:שורט|לונג) ולא ל(?:לונג|שורט)")
PCT_PART = re.compile(r"(?<![\d.])(\d{1,2}(?:\.\d+)?)\s*(?:%|אחוז)")
KEEP_FRAC = (("לשני שליש", 2 / 3), ("לחצי", 0.5), ("לשליש", 1 / 3), ("לרבע", 0.25))
PART_FRAC = (("שני שליש", 2 / 3), ("שלושה רבעים", 0.75), ("חצי", 0.5), ("שליש", 1 / 3), ("רבע", 0.25))
CANDLE = re.compile(r"סגירת\s+נר\s*(?:של\s+)?(שעתי|שעה|יומי|יום|4 שעות|ארבע שעות|15 דקות|רבע שעה)?")
ZONE = re.compile(r"באזור(?:\s+ה)?\s*(?:של\s*)?" + NUM + r"\s*[-–]\s*" + NUM)
PULLBACK = re.compile(r"בתיקון\s+ל\s*-?\s*" + NUM)
# (1.590, the chaos review: "נסדק מי שנכנס אתמול מחזיק" bought TQQQ: "מי שנכנס" is about the members, never his entry)
WHO_IN = re.compile(r"(?<![א-ת])(?:ל?מי|כל\s+מי|אלה|אלו)\s+ש(?:עוד\s+|כבר\s+|לא\s+)?[א-ת]+")
QUICK_IN = re.compile(r"אכנס|נכנסתי|נכנס|נכנסים|קניתי|קונה|אקנה|בפנים|כמות|הוספתי|מוסיף|אוסיף|הוספה|מחזיר|מחזק")


def _norm(text):
    """His text, cleaned (1.527): links and mentions out, "י ש" is "יש", his "לוונג" is "לונג", "OPEN AI" no ticker, a stop
    "ל BE" his entry."""
    t = re.sub(r"(?<![א-ת])י ש(?![א-ת])", "יש", _clean(text))
    t = re.sub(r"(?<![א-ת])([ולבמהש]{0,3})לוו+נג", r"\1לונג", t)
    t = re.sub(r"OPEN\s?AI", " ", t, flags=re.I)
    t = re.sub(r"((?:STOP|סטופ|SL)\S*)\s*(?:ל|ל-|ב)\s*-?\s*BE(?![A-Za-z])", r"\1 לכניסה", t, flags=re.I)
    return t


def _unneg(t):
    """The text with the verbs he negates blanked ("לא סוגרים עדיין": no close), and whether one was."""
    out, neg = t, False
    for m in NEG_ANY.finditer(t):
        w = re.match(r"\S+", t[m.end():])
        if not w:
            continue
        word = w.group(0)
        if (CLOSE_W.match(word) or PART_W.match(word) or CANCEL_W.match(word) or ADD_W.match(word) or FLIP_W.match(word)
                or re.match(r"[ולש]?(?:להיכנס|נכנס|נכנסים|אכנס|ניכנס|להזיז|תזיזו|לעדכן|מזיזים|להעלות|להוריד|לגעת|לקנות|קונה|מוכר)", word)):
            s, e = m.end(), m.end() + w.end()
            out = out[:s] + " " * (e - s) + out[e:]
            neg = True
    return out, neg


def _block_num(lines, word):
    """A template's block: the number right after his word on its line, or alone on the next line ("טריגר לכניסה\n3784")."""
    for i, line in enumerate(lines):
        m = re.search(word, line)
        if not m:
            continue
        rest = line[m.end():]
        n = re.match(r"[^\d]{0,40}?" + NUM + r"(?!\s*(?:%|אחוז))", rest)
        if n and not re.search(r"סיכון", rest[:n.start(1)]):
            return _num(n.group(1))
        nxt = next((x for x in lines[i + 1:] if x.strip()), "")
        n = re.fullmatch(r"\s*\$?" + NUM + r"\s*", nxt)
        if n:
            return _num(n.group(1))
    return None


def _span(rx, t, at):
    """The (start, end) of the piece of t around at, between two of rx's marks."""
    s = max([m.end() for m in rx.finditer(t) if m.end() <= at] or [0])
    e = min([m.start() for m in rx.finditer(t) if m.start() >= at] or [len(t)])
    return s, e


def _exit_side(t, verbs):
    """(1.530, the chaos review) The side an exit / a reduce closes, by the side words bound to its verb: (side, why).
    side: "short" / "long" / None (all, or none said); why: not understood (both bound to the verb, or only a side kept)."""
    if BOTH_W.search(t):
        return None, None
    no = NEG_SAID.sub(lambda m: " " * len(m.group(0)), t)
    marks = sorted([(m.start(), "short") for m in SIDE_ANY_S.finditer(no)] + [(m.start(), "long") for m in SIDE_ANY_L.finditer(no)])
    if not marks:
        return None, None
    live, kept = set(), set()
    for at, side in marks:
        cs, ce = _span(CLAUSE_END, t, at)
        keeps = [k.start() for k in KEEP_W.finditer(t, cs, ce)]
        ins = [k.start() for k in ENTRY_CL.finditer(t, cs, ce)]
        near = [v for v in verbs if cs <= v < ce]
        if near:  # (its verb's clause: kept / an entry's when such a word stands between the verb and it)
            v = min(near, key=lambda x: abs(x - at))
            keep = any(min(v, at) < k < max(v, at) for k in keeps)
            entry = any(min(v, at) < k < max(v, at) for k in ins)
        else:  # (a clause of its own: kept / an entry's when it says so)
            keep, entry = bool(keeps), bool(ins)
        if entry:
            continue  # (1.532: "מפרסם טריגר לכניסה לשורט": his next entry's side, never the exit's)
        (kept if keep else live).add(side)
    if len(live) == 1:
        return live.pop(), None
    if live:
        return None, "יציאה עם שני הכיוונים (לונג ושורט)"
    if not kept:
        return None, None
    return None, "רק צד שנשאר נאמר: לא ברור מה לסגור"


def _exit_cond(t, verbs):
    """(1.530, the chaos review) A condition / a question in an exit verb's own clause (or a clause before it, in its
    sentence), never one of another sentence, never his permission ("אם תרצו אפשר יותר") or his doubt ("לא ברור אם")."""
    for v in verbs:
        ss, se = _span(SENT_END, t, v)
        cs, ce = _span(CLAUSE_END, t, v)
        if (se < len(t) and t[se] == "?") or (ce < len(t) and t[ce] == "?") or re.search(r"(?<![א-ת])האם(?![א-ת])", t[ss:se]):
            return "סימן שאלה בהודעה"
        for m in COND_X.finditer(t, ss, se):
            if COND_FREE.search(t[ss:m.start()]) or COND_OPT.match(t[m.start():]):
                continue
            return "יציאה עם תנאי בלי מחיר"
    return None


# (1.590, the owner 17.12.2026: "לא כרטיס צל, הכל לשרת כמו שצריך". The chaos review of 1.589 found his comments beside an
#  exit's / a reduce's / a stop's verb read as his order of now: "ביטקוין אסור לסגור עכשיו" closed, "נסדק נממש מחר" sold
#  half now, "בזהב שווה לשקול לצמצם" sold. Such words by the verb: not understood, mailed at once. The review of the fix:
#  he often writes with no punctuation ("נסדק שורט יש לסגור נחכה לשבירה של נמוך"), so a word anywhere in the clause
#  stopped 43 of 62 real orders: a window by the verb instead)
_W = r"(?<![א-ת])[וש]?(?:%s)(?![א-ת])"
# (right before the verb (its "יש" / "לא" with it), within three words: a prohibition, a maybe, for others, his doubt.
#  Further back he describes the market ("אחרי ריצה יפה יש לממש חצי", "זהב עוד לא פרץ יש לסגור"): never counted)
NN_BEFORE = re.compile(_W % (
    r"אסור|מוקדם|אין\s+(?:סיבה|צורך|טעם)|לא\s+(?:צריך|חייבים|חובה|דחוף)|כש(?:י|נ|ה|ת)\S*|לכש(?!ל)\S*|שווה"
    # (1.591, the owner 17.12.2026: his "לדעתי / כדאי / אפשר לסגור" is his order, done. "אי אפשר", "לא כדאי",
    #  "כדאי לשקול" stay not now)
    r"|אי\s+אפשר|לשקול|לחשוב\s+על"
    r"|אולי|לשיקול\S*|תלוי|נשקול|שוקל|שוקלים|חושב|חושבת|חושבים|נראה\s+לי|נחכה|נמתין|בהמשך(?!\s+ל)|לדוגמה|ייתכן|יתכן|שנצטרך|אחרת|היה\s+צריך|חבל\s+ש\S*"
    r"|מי\s+ש(?:מעדיף|רוצה|מעוניין|מרגיש)|מחר|מחרתיים|בשבוע\s+הבא|מאוחר\s+יותר|הערב|הלילה|בערב|בלילה|בבוקר"
    # (1.590, the expert review: "לא מומלץ לסגור", "אל תמהרו לסגור", "במקום לסגור", "תכף נממש", and a time before the
    #  verb as after it: "בעוד שעה יש לסגור", "ב 16:00 יש לסגור", "בסוף היום נסגור")
    r"|לא\s+(?:מומלץ|ממהרים|למהר|נמהר|כדאי)|אל\s+ת(?:מהרו|מהר|סגרו|סגור|ממשו|ממש|צמצמו|צמצם|זיזו)|במקום|תכף|תיכף|בעוד\s+(?:שעה|חצי|כמה|רבע|\d+)"
    r"|בסוף\s+(?:היום|השבוע|המסחר)|סוף\s+השבוע|ביום\s+(?:ראשון|שני|שלישי|רביעי|חמישי|שישי)|עם\s+הפתיחה|בפתיחה|לקראת"
    r"|בשעה(?!\s+טובה)|עוד\s+(?:שעה|יום|יומיים|רבע\s+שעה|חצי\s+שעה|כמה\s+(?:דקות|שעות|ימים))"
    r"|כנראה|ת?היו\s+מוכנים|לא\s+הזמן|בדרך\s+כלל|חשבתי|פחות\s+לחוץ|לפני\s+ש"
    # (1.591, the chaos review of "כדאי / אפשר" done: his doubt, his look back, "in principle", "better not")
    r"|לא\s+(?:בטוח|בטוחה|בטוחים|יודע|יודעת|יודעים)|מתלבט\S*|(?:כדאי|אפשר)\s+היה|היה\s+(?:כדאי|אפשר)|בעיקרון|תיאורטית"
    r"|(?:כדאי|עדיף|רצוי)\s+שלא|חבל(?=\s*$)|שלא(?=\s*$)") + r"|(?<![\d:])\d{1,2}:\d\d(?![\d:])|(?<![א-ת])אם\s+(?:כדאי|אפשר)(?![א-ת])")
NN_NOTYET = re.compile(r"(?<!מי\sש)(?<!מי\s)(?<![א-ת])(?:עוד|עדיין)\s+לא\s*$")  # ("עוד לא לממש": right before the verb)
# (after the verb, up to his next verb: a time, a maybe, "again", at his target: "יש לממש חצי מכל עסקה פתוחה מחר")
NN_AFTER = re.compile(_W % (
    r"מחר|מחרתיים|בהמשך(?!\s+ל)|בערב|הערב|בלילה|הלילה|בבוקר|בסוף\s+(?:היום|השבוע|המסחר)|סוף\s+השבוע|בשבוע\s+(?:הבא|הקרוב)"
    r"|בימים\s+הקרובים|מאוחר\s+יותר|אחר\s+כך|אח\"כ|(?:לאחר|אחרי)(?!\s+(?:ה?ריצה|ה?עלייה|ה?ירידה|ה?זינוק|ה?ראלי|ה?תנועה|ה?רווח|שבוע))|תיכף|בקרוב|בפתיחה|עם\s+הפתיחה|בסגירה|בשעה(?!\s+טובה)"
    r"|עוד\s+(?:שעה|יום|יומיים|רבע\s+שעה|חצי\s+שעה|כמה\s+(?:דקות|שעות|ימים))"
    r"|בעוד\s+(?:שעה|חצי|כמה|רבע|\d+)|ביום\s+(?:ראשון|שני|שלישי|רביעי|חמישי|שישי|א|ב|ג|ד|ה|ו)|כש(?!ל)\S+|לכש\S+|אולי"
    r"|ביעד|ליעד|בתרחיש") + r"|(?<![\d:])\d{1,2}:\d\d(?![\d:])")
NN_NEXT = re.compile(r"^[וש]?(?:יש|ל(?:סגור|ממש|צמצם|הפחית|העביר|עדכן|הזיז|חכות|המתין|קחת|היכנס|הכניס|הוסיף|שים|הדק)"
                     r"|נ(?:סגור|ממש|צמצם|פחית|עביר|עדכן|זיז|חכה|מתין|יקח|קח|כנס|יכנס|וסיף|חזור|בדוק|משיך|ראה|פרסם)"
                     r"|א(?:פרסם|עדכן|חזור|כתוב|שלח)|יפורסם|יפורסמו|יעודכן|חוזרים|ממשיכים|מחכים|ממתינים)$")  # (his next verb: the window ends there)
# (the market's move read as a verb: "קפץ החוצה", "פרץ החוצה"; "הבנקים סגרו"; "וסוגר חלש")
NN_MKT = re.compile(r"^(?:קפץ|פרץ|פורץ|יצא|יוצא|נשבר|שובר|שבר|נפל|ירד|עלה)$")
NN_CANDLE = re.compile(r"^(?:חלש|חזק|נמוך|גבוה|מעל|מתחת|ירוק|אדום|ב?ירידה|בעלייה)$")
# (his sentence: for each to decide, optional)
NN_OTHERS = re.compile(r"(?<![א-ת])(?:לשיקול\S*|תלוי\s+ב(?:כם|ך|כן)|לפי\s+ראות\s+עיני\S*|מה\s+דעתכם|לפי\s+שיקול\S*|כל\s+אחד\s+לפי|כל\s+אחד\s+ו|לא\s+חובה|רשות|אופציונל\S*|לבחירת\S*"
                       r"|אבל\s+לא\s+(?:עכשיו|כרגע))(?![א-ת])"
                       # (1.591, the chaos review: "כדאי / אפשר" for some of you, with another choice, while he holds,
                       #  not required)
                       r"|(?<![א-ת])ל?(?:כל\s+)?מי\s+ש[^\n.;!?]{0,40}?(?<![א-ת])(?:אפשר|כדאי)(?![א-ת])"
                       r"|(?<![א-ת])(?:אפשר|כדאי)\s+ל[^\n.;!?]{0,40}?(?<![א-ת])ל?מי\s+ש"
                       r"|(?<![א-ת])(?:ל|ה)(?:מעוניינים|לחוצים|חוששים|רוצים)(?![א-ת])|(?<![א-ת])לבעלי(?![א-ת])"
                       r"|(?<![א-ת])(?:או|ואפשר|אפשר\s+גם)\s+ל(?:החזיק|המשיך|השאיר|הישאר|חכות|המתין)(?![א-ת])"
                       r"|(?<![א-ת])אבל\s+אני\s+(?:עוד\s+|עדיין\s+)?(?:מחזיק|נשאר|משאיר|מחכה|ממשיך|לא)(?![א-ת])"
                       r"|(?<![א-ת])לא\s+(?:חייבים|חייב|מחייב)(?![א-ת])(?!\s+ל)")
# (his report: "כבר מימשנו", "כבר סגרנו", a stop "כבר עודכן")
NN_REPORT = re.compile(r"(?<![א-ת])(?:כבר\s+(?:מימשנו|סגרנו|צמצמנו|הפחתנו|עדכנו|הזזנו|העברנו|יצאנו|עודכן|הועבר)"
                       r"|(?:מימשנו|סגרנו|צמצמנו|הפחתנו|עדכנו|הזזנו|העברנו|יצאנו|עודכן|הועבר)\s+כבר)(?![א-ת])")
# (a reminder / a repeat of a reduce sells another slice: in its sentence)
REPEAT = re.compile(r"(?<![א-ת])[וש]?מזכיר(?:ה|ים)?(?![א-ת])(?!\s+ש)|" + _W % (r"תזכורת|חוזר\s+על|חוזרים\s+על|פורסם|פספס\S*|כמו\s+שכתבתי|כפי\s+שכתבתי"
                          r"|כתבתי|שנכתב|הקודמת") + r"|(?<![א-ת])ל?מי\s+ש(?:עוד|עדיין)\s+לא(?![א-ת])")
VAGUE = re.compile(r"(?<![א-ת])(?:קצת|חלק|יחידה|משהו|מעט)(?![א-ת])")  # (a reduce of "a little": never half by default)
PERMIT = re.compile(r"(?<![א-ת])(?:ו?אם|במידה\s*ו?)\s+(?:תרצו|תרצה|רוצים|בא\s+לכם|מתאים\s+לכם|אתם\s+רוצים)[^\n.,;!?]*")
NN_NOW = re.compile(r"(?<![א-ת])(?:עכשיו|כרגע|מיד|מיידי|מיידית)(?![א-ת])")
NN_EVENT = re.compile(r"^(?:יש|נתון|נתונים|דוח|דו\"ח|הודעה|נאום|החלטה|ריבית|מגיע|מגיעה)$")  # ("תיכף נתון": the time is the data's)
NN_SHOW = re.compile(r"^(?:מראה|מראים|עולה|יורד|שובר|פורץ|נוגע|בודק|מגיע|חוזר|מתקן|עלה|ירד)$")  # ("שוב מראה כוח")
NOUN_V = re.compile(r"^[וה]?(?:מימוש|סגירה|סגירת|צמצום|הפחתה|יציאה)$")


def _not_now(t, verbs, repeat=False, stop=False):
    """(1.590) Not his order of now: why, or None. A prohibition / a maybe / his doubt / a time right before the verb
    (three words), a time / a maybe / "again" after it up to his next verb, the market's move read as the verb, his
    sentence for each to decide, his report ("כבר מימשנו"), a reduce's reminder. Three reviews of 1.589's chaos found
    both sides: his comments done as orders, and (a clause-wide window) his real orders with no punctuation blocked.
    His bare "נסגור" / "נממש" is his order (as before); with a time after it, it is his plan."""
    for v in verbs:
        ss, se = _span(SENT_END, t, v)
        sent = PERMIT.sub(" ", t[ss:se])
        if repeat and REPEAT.search(sent):
            return "תזכורת / חזרה על צמצום: לא מוכרים עוד נתח לבד"
        if NN_OTHERS.search(sent):
            return "לשיקולכם / לא חובה / כל אחד לפי התיק: לא הוראה, לא מבוצע לבד"
        if NN_REPORT.search(sent):
            return "דיווח שלו ('כבר מימשנו'), לא הוראה: לא מבוצע לבד"
    first = set()
    for v in sorted(verbs):
        cs, ce = _span(CLAUSE_END, t, v)
        bw = PERMIT.sub(" ", t[cs:v]).split()
        aw = t[v:ce].split()
        verb = aw[0] if aw else ""
        if NOUN_V.match(verb) and len(verbs) > 1:
            continue  # ("מימוש חלקי אפשר לממש חצי": the verb after it is read)
        if (NOUN_V.match(verb) and aw[1:2] == ["רווחים"] and re.search(r"(?<![א-ת])בשוק(?![א-ת])", t[v:ce])):
            return "מימוש רווחים בשוק: תיאור השוק, לא הוראה: לא מבוצע לבד"
        k = len(bw)
        if k and bw[-1] in ("יש", "ויש", "שיש"):  # ("... יש לסגור": the three words before "יש")
            if k > 1 and bw[-2] == "תמיד":
                return "כלל שלו ('תמיד יש לסגור'), לא הוראה לעכשיו: לא מבוצע לבד"
            k -= 1
        nw = bw[max(0, k - 3):k]
        for j in range(len(nw) - 1, -1, -1) if k < len(bw) else ():  # ("מוקדם לחגוג יש לסגור": his flag ends at its
            # own infinitive, "יש" then begins his order; "שווה לשקול לצמצם" stays one)
            pair = " ".join(nw[max(0, j - 1):j + 1])
            if (re.match(r"^ל[א-ת]{3,}$", nw[j]) and not any(m.end() == len(pair) for m in NN_BEFORE.finditer(pair))
                    and not re.match(r"^ל(?:ה?יעד|כניסה|מחיר|רמה|אזור|תמיכה|התנגדות|ממוצע|שיא|פריצה|שבירה|גבוה|נמוך)", nw[j])
                    and not any(re.match(r"^ל?כש", w) for w in nw[:j])):  # ("כשיגיע ליעד יש לממש": his condition)
                nw = nw[j + 1:]
                break
        near = " ".join(nw)
        last = bw[k - 1] if k else ""
        if cs not in first and (NN_BEFORE.search(near) or NN_NOTYET.search(" ".join(bw[:k]))
                                or re.match(r"^ו?(?:תיכף|בקרוב|אח\"כ)$", last)
                                or (re.match(r"^ו?נ[א-ת]{3,}$", verb) and re.search(  # ("אחרי ההודעה נממש": his plan)
                                    r"(?<![א-ת])(?:אחרי|לאחר)(?![א-ת])", near))
                                or (re.match(r"^ו?אז$", last) and re.search(  # ("נחכה ל CPI ואז נממש")
                                    r"(?<![א-ת])(?:נחכה|נמתין|אחרי|לאחר|כש)", " ".join(bw[:k - 1])))):
            # (only his clause's first verb: "יש לממש חצי שווה לקחת רווח" is his order and his reason)
            return "לא הוראה לעכשיו (מחר / אולי / שווה לשקול / אסור): לא מבוצע לבד"
        if repeat and re.search(r"(?<![א-ת])ו?שוב(?![א-ת])", near):  # ("ביטקוין שוב לממש חצי")
            return "לא הוראה לעכשיו (שוב: תזכורת): לא מבוצע לבד"
        first.add(cs)
        after = []
        for x in ([] if re.match(r"^[וש]?(?!ל)[א-ת]{3,}(?:תי|נו)$", verb) else aw[1:8]):  # ("סגרתי בבוקר": done)
            if NN_NEXT.match(x) and not (stop and x.startswith("ל")):
                break  # (his next verb; a stop's "לכניסה" is its price)
            after.append(x)
        ja, rest = " ".join(after), " ".join(aw[1:])
        for m in NN_AFTER.finditer(ja):
            nxt, pre = rest[m.end():].split(), ja[:m.start()]
            if re.search(r"(?<![א-ת])ו?(?:לפני|עד|בגלל|לקראת|מפני)(?![א-ת])", pre) or NN_NOW.search(pre):
                continue  # ("לסגור לפני סוף השבוע", "לסגור לפני הנתון מחר", "לסגור עכשיו, בעוד שעה נתון": now complies)
            if re.match(r"^ל?ב?יעד", m.group()) and re.search(r"(?<![א-ת])(?:הגענו|הגיע|הגיעו|הגיעה|נגענו|נגע)\s*$", pre):
                continue  # ("יש לסגור הגענו ליעד": his reason, done)
            if (re.search(r"(?<![א-ת])(?:ש?(?:נכנס\S*|נפתח\S*|פתחנו|קנינו)|מאתמול)(?![א-ת])", pre)
                    or re.search(r"(?<![א-ת])מ-?\s*$", pre)):
                continue  # (the time names his trade: "את העסקה שנכנסנו אליה בבוקר", "את הלונג מ 14:30": which lot, read so)
            if m.group().startswith("כש") and NN_NOW.search(" ".join(nxt[:3])):
                continue  # ("כשהשוק פתוח מיד")
            if not (nxt and (NN_EVENT.match(nxt[0]) or NN_NEXT.match(nxt[0]))  # ("תיכף אפרסם": his next verb's time)
                    and not re.match(r"(?:לאחר|אחרי|כש)", m.group())):
                return "לא הוראה לעכשיו (מחר / בהמשך / ביעד / אולי): לא מבוצע לבד"
        if repeat:
            for m in re.finditer(r"(?<![א-ת])שוב(?![א-ת])", ja):
                nxt = ja[m.end():].split()[:1]
                if not (nxt and NN_SHOW.match(nxt[0])):
                    return "לא הוראה לעכשיו (שוב: תזכורת): לא מבוצע לבד"
        prev = bw[-1] if bw else ""
        if ((verb == "החוצה" and NN_MKT.match(prev))
                or (re.match(r"^ו?סגרו$", verb) and [w for w in bw if not tickers(w)])
                or (re.match(r"^[וש]?(?:סוגר|נסגר|סגר)$", verb) and aw[1:2] and NN_CANDLE.match(aw[1]))
                or (re.match(r"^ו?(?:חותך|חתך|חותכת)$", verb) and re.search(  # ("חותך את הממוצע": the price crosses it)
                    r"(?<![א-ת])(?:את\s+)?ה?(?:ממוצע|קו|תמיכה|התנגדות|טווח|רמה|גבוה|נמוך)", " ".join(aw[1:4])))):
            return "תנועה של השוק ('פרץ החוצה', 'סגרו', 'וסוגר חלש'), לא הוראה: לא מבוצע לבד"
    return None


def _report_day(t):
    """(1.530, the chaos review) His report's day: "אתמול" / "שבוע שעבר" of his act, never of a lot ("מאתמול", "העסקה של
    אתמול", "משבוע שעבר", "שנכנסה אתמול")."""
    for m in re.finditer(r"(?<![א-ת])(?:אתמול|(?:ב|ה|בה)?שבוע\s+שעבר)(?![א-ת])", t):
        if not re.search(r"(?:של|שנכנס\S*|עסק\S*|כניס\S*|פוזיצי\S*)\s+$", t[:m.start()]):
            return True
    return False


def _scope(tn, t, side=False):
    """Which of his lots an exit / a reduce / a stop is about (1.527). side: the exit's own (1.530), else by its words.
    (1.532) "which": all / last / first (n) / lastn (n: his last n) / count (n said with no first / last: exactly n open,
    else not understood) / one (one lot named by a filter: the trigger's, the add, yesterday's: exactly one, else not
    understood); "adds": his adds only."""
    t = _num_words(t)
    sc = {}
    s, l = bool(SIDE_ANY_S.search(NEG_SAID.sub(" ", t))), bool(SIDE_ANY_L.search(NEG_SAID.sub(" ", t)))
    if side is not False:
        if side:
            sc["side"] = side
    elif s != l:
        sc["side"] = "short" if s else "long"
    if LASTN_S.search(t):
        sc["which"], sc["n"] = "lastn", int(LASTN_S.search(t).group(1))
    elif LAST_S.search(t):
        sc["which"] = "last"
    elif FIRST_S.search(t):
        m_ = FIRST_S.search(t)
        sc["which"], sc["n"] = "first", int(m_.group(1) or m_.group(2) or 1)
    elif COUNT_S.search(t):
        m_ = COUNT_S.search(t)
        sc["which"], sc["n"] = "count", int(m_.group(1) or m_.group(2) or 1)
    else:
        sc["which"] = "all"
    for k, rx in (("losers", LOSERS), ("in_profit", IN_PROFIT), ("before_week", BEFORE_WEEK), ("yesterday", YESTERDAY),
                  ("via_trigger", VIA_TRIG), ("adds", ADDS)):
        if rx.search(t) and not (k == "in_profit" and sc.get("losers")):
            sc[k] = True
    if (sc["which"] == "all" and any(sc.get(k) for k in ("via_trigger", "yesterday", "before_week", "adds"))
            and ONE_W.search(t) and not MANY_W.search(t)):
        sc["which"] = "one"  # ("העסקה של אתמול", "ההוספה", "עסקת הטריגר": one lot of his, exactly)
    return sc


def _num_words(t):
    """(1.532) "שתי העסקאות", "בשתי העסקאות", "שלוש הראשונות": the number as digits, before a lot's word."""
    for w_, d_ in NUM_W:
        t = re.sub(r"(?<![א-ת])([במלו]?)(?:" + w_ + r")" + NUM_AT, r"\g<1>" + d_ + " ", t)
    return t


SELECTORS = (LASTN_S, LAST_S, FIRST_S, COUNT_S, VIA_TRIG, ADDS, YESTERDAY, BEFORE_WEEK, IN_PROFIT, LOSERS)


def _lot_unsure(t):
    """(1.532) His lots named in a way not read exactly: why (not understood, mailed only), else None. A word of a lot's
    place ("הלפני אחרונה", "השנייה", "המקורית", "של הבוקר"); his last and his first both; an ordinal ("אחרונה",
    "ראשון") the scope's own patterns didn't take, unless of a time or a target ("בשעה האחרונה", "ביעד הראשון")."""
    t = _num_words(t)
    m = UNSURE_LOT.search(t)
    if m:
        return f"לא ברור לאיזו עסקה שלו הוא מתכוון ({m.group(0).strip()}): לא נעשה כלום"
    if (LAST_S.search(t) or LASTN_S.search(t)) and FIRST_S.search(t):
        return "גם העסקה האחרונה וגם הראשונה באותה הודעה: לא ברור לאילו הוא מתכוון"
    f = FIRST_S.search(t)
    if f and not (f.group(1) or f.group(2)) and re.search(r"(?:ות|ים)$", f.group(0)):
        return "העסקאות הראשונות בלי מספר: לא ברור כמה, לא נעשה כלום"
    if sum(1 for rx in SELECTORS if rx.search(t)) >= 2 and re.search(r"(?<![א-ת])(?:ואת|וגם|וכן)(?![א-ת])", t):
        return "כמה עסקאות שונות שלו באותה הודעה (ו'את'): לא ברור לאילו הוא מתכוון, לא נעשה כלום"
    taken = [m.span() for rx in (LASTN_S, LAST_S, FIRST_S, ADDS) for m in rx.finditer(t)]
    for m in ORDINAL.finditer(t):
        if any(a <= m.start() < b for a, b in taken) or ORD_FREE.search(t[max(0, m.start() - 14):m.start()]):
            continue
        return f"לא ברור לאיזו עסקה שלו הוא מתכוון ({m.group(0).strip()}): לא נעשה כלום"
    return None


def _part(t, verb_at):
    """The share of his lots sold: "חצי" half, "ל"+fraction keeps that much ("להפחית לשליש": two thirds out), "30%"; None:
    not said; 1.0: all of them."""
    for w, f in KEEP_FRAC:
        if re.search(HB + w + HE, t):
            return round(1 - f, 6)
    if re.search(HB + r"מחצי" + HE, t):
        return 0.5
    for w, f in PART_FRAC:
        if re.search(HB + r"(?:ב|ל|ה)?" + w + HE + r"(?!\s+(?:שעה|יום|דקה|שנה))", t):
            return f
    m = PCT_PART.search(t, verb_at)
    if m and not re.search(r"סיכון\s*$", t[:m.start()]):
        return min(1.0, _num(m.group(1)) / 100)
    if re.search(r"(?<![א-ת])(?:הכל|את כל|כל העסקאות|כל מה|כולן|כולם)(?![א-ת])", t):
        return 1.0
    return None


def _acts(line):
    """(1.527, the chaos re-check) A line with a trade's words in it, by the parser's own regexes: an exit, a reduce, a
    stop moved / hit / his entry, a cancel, a flip, a target, an add, his trigger moved, an entry, a side, what he holds."""
    tn = _norm(line)
    return bool(CLOSE_W.search(tn) or PART_W.search(tn) or STOP_V.search(tn) or ADD_W.search(tn) or CANCEL_W.search(tn)
                or FLIP_W.search(tn) or TP_SET.search(tn) or TP_OFF.search(tn) or TRIG_MOVE.search(tn) or STOPPED.search(tn)
                or NOT_CAUGHT.search(tn) or PREV_MSG.search(tn) or SIDE_FIX.search(tn) or STOP_FIX.search(tn)
                or BREAKEVEN.search(tn) or PASSIVE.search(tn) or OPTIONAL.search(tn) or QUICK_IN.search(tn)
                or SIDE_ANY_S.search(tn) or SIDE_ANY_L.search(tn) or STOP.search(tn) or TP.search(tn)
                or re.search(r"טרייל|(?:סטופ|STOP|SL)\S*", tn, re.I))


def parse(text, context=None):
    """One message into what it asks: {"kind": enter / flip / reduce / exit / cancel / stop / tp / move_trigger / unclear /
    info, "symbol", "asset": stock / future / proxy, "side": long / short, "side_said", "size" (of the owner's size for a
    trade; None: not said), "trigger": {"dir": above / below, "price", "via": trigger / limit / above / below, "candle"} or
    None, "stop", "stop_pts", "stop_pct", "tp", "tp_pts", "risk_pct", "detailed", "full" (his whole template: his side,
    how it goes in, a STOP)}. An exit / a reduce: "scope" {"which": all / last / first / count, "n", "side", "in_profit",
    "losers", "before_week", "yesterday", "via_trigger"} ("last" / "first" kept as before), a reduce its "part" (or its
    "size" kept, the quick line's "לכמות קטנה"). A stop: "move" {"pts", "dir": above / below / profit / loss / None,
    "level", "which", "fix"}. "unclear": not understood (1.527: never opens; "review" says why).
    context: the one instrument of his open (receive() gives it only when exactly one is): an exit / a reduce / a stop
    without a symbol is about it ("assumed"). An entry without one never is (1.496): "unclear", no_symbol."""
    t = _norm(text)
    tn, negated = _unneg(t)
    lines = [x for x in t.split("\n") if x.strip()]
    # (1.527: the instrument is his first line's that names one; "בעיקר זהב ונסדק" in later prose never changes it)
    syms = next((s for s in (tickers(x) for x in lines) if s), [])
    if re.match(r"\s*כסף\s+[ול]?(?:לונג|שורט)(?![א-ת])", t):  # ("כסף לונג": silver; "בתוך הכסף" never is)
        syms = ["SILVER"] + [x for x in syms if x != "SILVER"]
    seen, uniq = set(), []
    for x in syms:  # ("זהב (XAUUSD)": one asset)
        u = PROXY_ALIAS.get(x, x)
        if u not in seen:
            seen.add(u)
            uniq.append(x)
    syms = uniq
    # (1.527, the chaos review: every instrument he names on any line: an exit / a stop naming two is not understood,
    #  "נסדק ממשיכים להחזיק\nזהב יש לסגור" never sells the first line's)
    #  A line naming one with no word of a trade in it ("...בעיקר זהב ונסדק", his commentary) is not counted; one with
    #  none followed by a line of a trade's words that names none ("זהב:\nיש לסגור") counts with it. A trade's words:
    #  the parser's own (_acts), never a list of its own beside them (the re-check: "זהב החוצה" sold TQQQ)
    every, seen = [], set()
    named = [(ln, tickers(ln)) for ln in lines]
    for n_, (ln, ts) in enumerate(named):
        nxt = next(((x, xt) for x, xt in named[n_ + 1:] if x.strip()), ("", []))
        # (1.530: a line of instruments alone, "יש לסגור:\nזהב\nנסדק", always counts)
        alone = bool(ts) and all(tickers(w) or w in ("ו", "גם", "וגם", "את", "ואת")
                                 for w in re.findall(r"[A-Za-z&$]+|[א-ת\"']+", ln))
        acts = alone or _acts(ln) or (not nxt[1] and _acts(nxt[0]))
        for x in (ts if acts else [y for y in ts if y in syms]):  # (the header's own instrument: always counted)
            u = PROXY_ALIAS.get(x, x)
            if u not in seen:
                seen.add(u)
                every.append(x)
    out = {"kind": "info", "symbol": None, "asset": "stock", "side": "long", "size": size_of(t), "trigger": None,
           "stop": None, "stop_pts": None, "tp": None, "tp_pts": None, "risk_pct": None, "detailed": False, "stop_pct": None}
    m = STOP.search(re.sub(r"(\d),(\d{1,2})(?!\d)", r"\1.\2", t))  # ("1,5%" is 1.5)
    if m:  # (1.520: "סטופ 7%" is 7% from the price, never a price of 7; the owner: "as he says it")
        unit = m.group(2) or ""
        out["stop_pct" if unit.startswith(("%", "אחוז")) else "stop_pts" if unit else "stop"] = _num(m.group(1))
    m = TP.search(t)
    if m and not (m.group(2) or "").startswith(("%", "אחוז")):  # ("יעד 3%" is no price of 3: left out, 1.520)
        out["tp_pts" if m.group(2) else "tp"] = _num(m.group(1))
    m = RISK.search(t)
    if m:
        out["risk_pct"] = _rnum(m.group(1) or m.group(2))
    said = NEG_SAID.sub(" ", t)  # ("לונג ולא שורט": the side he negates is not his)
    shorts, longs = bool(SIDE_SHORT.search(said)), bool(SIDE_LONG.search(said))
    if shorts and not longs:
        out["side"] = "short"
    out["side_said"] = shorts or longs
    if shorts and longs:
        out["both_sides"] = True
    has_stop = bool(out["stop"] or out["stop_pts"] or out["stop_pct"])
    # (1.527: how his entry goes in: a trigger (a long's above, a short's below), a limit (a long's below, a short's above),
    #  "מעל / פריצה" above, "מתחת / שבירה" below, a zone or "בתיקון ל" a limit; "עם סגירת נר" its candle's close)
    k = -1 if out["side"] == "short" else 1
    trig = _block_num(lines, r"טריגר(?:\s+(?:לכניסה|כניסה|לונג|שורט))*")
    lim = _block_num(lines, r"לימיט(?:\s+(?:למכירה|לקנייה|לקניה|בהמתנה))*")
    zone, pull = ZONE.search(t), PULLBACK.search(t)
    if lim is not None:
        out["trigger"] = {"dir": "above" if k < 0 else "below", "price": lim, "via": "limit"}
    elif trig is not None:
        out["trigger"] = {"dir": "above" if k > 0 else "below", "price": trig, "via": "trigger"}
    elif zone:
        a, b = _num(zone.group(1)), _num(zone.group(2))
        out["trigger"] = {"dir": "above" if k < 0 else "below", "price": min(a, b) if k < 0 else max(a, b), "via": "limit"}
    elif pull:
        out["trigger"] = {"dir": "above" if k < 0 else "below", "price": _num(pull.group(1)), "via": "limit"}
    else:
        m = ABOVE.search(t)
        if m:
            out["trigger"] = {"dir": "above", "price": _num(m.group(1)), "via": "above"}
        m = BELOW.search(t)
        if m and not out["trigger"]:
            out["trigger"] = {"dir": "below", "price": _num(m.group(1)), "via": "below"}
    c = CANDLE.search(t)
    if out["trigger"] and c:  # ("בפריצת 3810 עם סגירת נר שעתי": an entry on the candle's close, never a close of his)
        out["trigger"]["candle"] = {"יומי": "1d", "יום": "1d", "4 שעות": "4h", "ארבע שעות": "4h", "15 דקות": "15m",
                                    "רבע שעה": "15m"}.get(c.group(1) or "", "1h")
    out["detailed"] = bool(has_stop and (out["risk_pct"] or "כניסה" in t))
    out["template"] = bool(("כניסה" in t or out["trigger"]) and has_stop and out["risk_pct"])
    out["full"] = bool(out["side_said"] and has_stop and (re.search(r"כניסה|טריגר|לימיט", t) or out["trigger"]))
    verb_at = 0
    closes, parts_ = list(CLOSE_W.finditer(tn)), list(PART_W.finditer(tn))
    live = [m for m in closes + parts_ if not PLAN_W.match(m.group(0))]
    close, part_v = (closes or [None])[0], (parts_ or [None])[0]
    if out["full"]:
        # (1.529, the owner's yes: in his template, his plan ("נממש בדרך") / his report ("מימשנו") are left out: it enters;
        #  "יש לסגור", "סוגרים", "ממשים", "החוצה" there still make it not understood)
        if closes + parts_ and not live:
            out["plan_words"] = True
        close = next((m for m in closes if not PLAN_W.match(m.group(0))), None)
        part_v = next((m for m in parts_ if not PLAN_W.match(m.group(0))), None)
    # (1.527, the chaos review: a template's "לבטל אם לא נתפס עד הערב" is his order's end, never a cancel of now)
    tc = COND_LINE.sub(" ", tn) if out["full"] else tn
    cancel = CANCEL_W.search(tc) and not CANCEL_LEG.search(tc) and not TP_OFF.search(tc)
    add, flip = ADD_W.search(tn), FLIP_W.search(tn)
    stop_v = STOP_V.search(tn) and not (out["full"] and not re.search(
        r"לעדכן|עדכון|להזיז|לכניסה|הכוונה|תיקון|ברייק", tn))  # (a template's own "STOP\n3804" is no stop moved)
    tp_v = TP_SET.search(tn) or TP_OFF.search(tn)
    out["review"] = ("סימן שאלה בהודעה" if "?" in t else "שלילה לפני הכיוון" if NEG_SIDE.search(t)
                     else "הודעה ארוכה: אולי נקטעה בדרך" if len(text or "") >= TRUNCATED else None)
    rp = out["risk_pct"]
    if rp is not None and not RISK_RANGE[0] <= rp <= RISK_RANGE[1]:  # (said only: since 1.522 it never sizes a trade)
        out["risk_note"] = f"סיכון {rp:g}% מחוץ לטווח {RISK_RANGE[0]:g}-{RISK_RANGE[1]:g}% (לא משנה את הגודל)"
    action = None
    if NOT_CAUGHT.search(COND_LINE.sub(" ", t)) and re.search(r"טריגר|לימיט|STOP|סטופ", t, re.I):
        # (1.527: "לבטל אם לא נתפס" is a condition (his template's own end): never "not caught" now)
        out["note"] = "not_caught"  # ("הטריגר לונג ב 3804 לא נתפס": his pending order is off; information)
        action = "info"
    elif SIDE_FIX.search(t):
        action, out["review"] = "unclear", "תיקון כיוון של הודעה קודמת: לא מבוצע לבד"
    elif STOP_FIX.search(t) and not out["full"]:  # ("הכוונה הייתה לסטופ ב 3784. עודכן": his last lot's stop)
        out["move"] = {"pts": 0.0, "dir": None, "level": _num(STOP_FIX.search(t).group(1)), "which": "last", "fix": True}
        action = "stop"
    elif out["full"] and (close or part_v) and not flip:
        # (1.527, the chaos review: his template with an exit's / a reduce's words ("ביעד הראשון נממש חצי", "את הלונג
        #  סגרתי"): not understood, what we hold tightened: never an exit, a reduce, or an entry beside it)
        action, out["review"], out["exitish"] = "unclear", "תבנית כניסה עם מילים של יציאה / מימוש: לא מבוצע לבד", True
    elif out["full"] and not (close or part_v or cancel or stop_v) or (out["full"] and flip):
        action = "flip" if flip else "enter"
    elif OPTIONAL.search(t):
        action = "info"  # ("מי שרוצה יכול לממש חלק, אני נשאר", "עדיין בתוקף": for others, or as before)
    elif STOPPED.search(tn) and not NOT_CAUGHT.search(t):
        # ("הסטופ שלנו נתפס בעסקה האחרונה": he is out of it. 1.527, the chaos review: "אם הסטופ נתפס..." is a condition,
        #  information; the lots his words name (his last, his first, all of them said), never a default: unsure, information)
        sc_ = _scope(tn, t)
        if COND.search(t):
            action, out["note"] = "info", "stopped_if"
        elif sc_["which"] == "all" and not ALL_SAID.search(t):
            action, out["note"] = "info", "stopped_which"
        else:
            action, out["stopped"] = "exit", True
    elif TRIG_MOVE.search(tn):
        m = TRIG_MOVE.search(tn)
        out["trigger_to"] = _num(m.group(1) or m.group(2))
        action = "move_trigger"
    elif PREV_MSG.search(t):
        action, out["prev"] = "cancel", True
    elif cancel and (TRADE.search(t) or re.search(r"טריגר|לימיט|הזמנה", t) or len(t.strip()) <= 60):
        action = "cancel"
    elif tp_v:
        action = "tp"
        m = TP_SET.search(tn)
        out["tp_to"] = _num(m.group(1)) if m else None
        out["tp_off"] = bool(TP_OFF.search(tn))
    elif re.search(r"טרייל|ביטול (?:ה)?(?:סטופ|STOP)", tn, re.I) and re.search(r"סטופ|STOP|SL", tn, re.I):
        action, out["review"], out["exitish"] = "unclear", "סטופ במילים שלא מבוצעות לבד (נגרר / ביטול)", True
    elif stop_v and negated:
        action = "info"  # ("לא להזיז סטופ לכניסה עדיין", "אל תזיזו": nothing he does)
    elif stop_v and "?" in t:
        action, out["review"] = "unclear", "סימן שאלה בהודעה"  # (a question: never moved; what we hold is tightened)
    elif stop_v:
        action = "stop"
    elif close or part_v:
        verb_at = (close or part_v).start()
        action = "exit" if close and not part_v else "reduce"
        # (1.530: "סגרתי" / "מימשתי" alone, of yesterday or before ("ביטקוין סגרתי אתמול"), is his report: information. His
        #  "IONQ יצאתי" of now is his trade, copied as since 1.496)
        if all(PAST_W.match(m.group(0)) for m in closes + parts_) and _report_day(t):
            action, out["note"] = "info", "his_report"
    elif negated:
        action = "info"  # ("לא סוגרים עדיין, מחזיקים": nothing he does)
    if action is None and (PASSIVE.search(t) or (INFO.search(t) and not out["detailed"])):
        action = "info"
    if action == "info":
        return out
    if action is None and ENTER.search(WHO_IN.sub(" ", SIDE_OTHER.sub(" ", tn))):
        action = "enter"  # (his quick line: "IONQ כמות מלאה", "VRT מעל 240 אכנס חצי כמות"; "הדאו בשורט כבר" is none: 1.520)
    if (VIDEO.search(text or "") and action is None and not out["template"] and not out["detailed"] and not out["trigger"]
            and out["size"] is None and not any(out[k_] for k_ in ("stop", "stop_pts", "stop_pct", "tp", "tp_pts", "risk_pct"))):
        out["video"] = True  # (1.516: a video / live post with nothing of a trade in it: information, never entry buttons)
        return out
    # (1.530, the chaos review of the splitter: "הייתי סוגר", a question, both sides, "חוץ מ", a condition with no price: not
    #  understood, mailed only)
    exit_side = False
    if action in ("exit", "reduce"):
        verbs = [m.start() for m in closes + parts_ if not (out["full"] and PLAN_W.match(m.group(0)))] or [verb_at]
        exit_side, side_why = _exit_side(t, verbs)
        why = ("'הייתי' עם יציאה: מה שהוא היה עושה, לא הוראה" if HYPO.search(t) else
               side_why if side_why else
               "יציאה עם 'חוץ מ' / 'מלבד' / 'בלי'" if EXCLUDE.search(t) or any(
                   tickers(w.group(1)) or re.match(r"[וה]?(?:עסק|פוזיצי|כניס|אחרונ|ראשונ|שני|לונג|שורט)", w.group(1))
                   for w in WITHOUT.finditer(t)) else
               (None if out["trigger"] else _exit_cond(t, verbs)) or _not_now(t, verbs, action == "reduce"))
        if why:
            action, out["review"], out["exitish"] = "unclear", why, True
    # (1.527, the owner: an exit / a reduce / a stop moved / a cancel never opens a position, whatever side word it has)
    if action in ("exit", "reduce"):
        part = _part(tn, verb_at)
        if out["size"] is not None and re.search(r"כמות", t) and not re.search(r"(?<![א-ת])ל?חצי|שליש|רבע", t):
            part = None  # (the quick line's "הפחתתי לכמות קטנה": down to that size, kept as before)
        elif part is not None:
            out["size"] = None
        if part is not None and part >= 1 - 1e-9:
            action = "exit"
        elif part is not None:
            action, out["part"] = "reduce", part
        elif action == "exit" and re.search(r"(?<![א-ת])(?:חלק|קצת)(?![א-ת])", t):
            action = "reduce"
    if action == "reduce" and not out["trigger"]:  # (1.590: "תזכורת: נסדק לסגור חצי" is a reduce after its part)
        why = _not_now(t, [m.start() for m in closes + parts_] or [verb_at], True)
        if why:
            action, out["review"], out["exitish"] = "unclear", why, True
    if action == "reduce" and out.get("part") is None and out.get("size") is None and VAGUE.search(t):
        action, out["review"], out["exitish"] = "unclear", "צמצום בלי כמות ('קצת' / 'חלק'): לא ברור כמה", True
    if action == "stop" and not out["full"]:  # (a stop's "מעל" is never armed: its condition, mailed)
        sv = [m.start() for m in STOP_V.finditer(tn)] or [0]
        why = (_exit_cond(t, sv) or _not_now(t, sv, stop=True)
               or ("סטופ שעודכן אתמול: דיווח, לא הוראה" if any(
                   _report_day(x) or (YESTERDAY.search(x) and re.search(
                       r"(?<![א-ת])(?:עדכנו|הזזנו|העברנו|עודכן|הועבר|הוזז)(?![א-ת])", x))
                   for x in (t[slice(*_span(SENT_END, t, v))] for v in sv)) else None))
        if why:
            action, out["review"], out["exitish"] = "unclear", why, True
    if action in ("exit", "reduce", "stop"):
        # (1.532: which of his lots, read exactly or not at all; a stop's "חוץ מ" as an exit's)
        why = _lot_unsure(t) or ("הזזת סטופ עם 'חוץ מ' / 'מלבד': לא ברור באילו עסקאות" if action == "stop" and EXCLUDE.search(t)
                                 else None)
        if why:
            out["review"] = why
            if action != "stop":
                out["exitish"] = True
            action = "unclear"
    if action in ("exit", "reduce", "stop", "cancel", "tp"):
        sc = _scope(tn, t, exit_side if action in ("exit", "reduce") else False)
        out["scope"] = sc
        if sc.get("side"):
            out.update(side=sc["side"], side_said=True)
        else:
            out.update(side="long", side_said=False)
        if action == "exit" and sc["which"] == "last":
            out["last"] = True
        elif action == "exit" and sc["which"] == "first":
            out["first"] = sc["n"]
        elif action == "exit" and sc["which"] in ("count", "lastn"):
            out["count"] = sc["n"]
    if action == "stop":
        mv = out.get("move") or {}
        if not mv:
            pts = MOVE_PTS.search(tn)
            lvl = STOP_LEVEL.search(tn)
            if pts and re.search(r"סטופ|STOP|SL", tn, re.I):
                after = tn[pts.end():pts.end() + 25]
                mv = {"pts": _num(pts.group(1)),
                      "dir": ("above" if re.search(r"מעל", after) else "below" if re.search(r"מתחת", after)
                              else "profit" if re.search(r"רווח", after) else "loss" if re.search(r"הפסד", after) else None)}
            elif lvl:
                mv = {"pts": 0.0, "dir": None, "level": _num(lvl.group(1))}
            elif BREAKEVEN.search(tn) and re.search(r"סטופ|STOP|SL|ברייק", tn, re.I):
                mv = {"pts": 0.0, "dir": None}
        if mv:
            sc = out["scope"]
            mv.setdefault("which", ("first", sc["n"]) if sc["which"] == "first" else "last" if sc["which"] == "last" else "all")
            # (1.532: his lots it names are picked by the scope itself, as an exit's: _named_lots)
            out["move"] = mv
        else:
            action, out["review"] = "unclear", "מילים של סטופ בלי רמה ברורה"
    if action == "enter" and out.get("both_sides"):
        action, out["review"] = "unclear", "גם לונג וגם שורט בהודעה"
    if action == "enter" and out["review"] and not (out["review"].startswith("הודעה ארוכה") and out["full"]):
        action = "unclear"  # (1.527: a question, a "not" before his side, cut off: never opens; said)
    if action == "enter" and (close or part_v or cancel or stop_v):
        action, out["review"] = "unclear", "מילים של יציאה / הזזת סטופ עם כניסה"
    if action in ("enter", "flip") and ADD_W.search(tn) and (out["detailed"] or out["side_said"] or out["size"] is not None):
        out["add"] = True  # ("מחזיר סטופ לכניסה" is no add: an add names its side, its size, or is a detailed signal)
    if action == "flip" and (close or part_v):
        out["close_only"] = True  # ("יוצאים מהשורט ועוברים ללונג": an exit's words: live, it only closes; 1.527)
    if out["full"] and action in ("enter", "flip"):
        out["lot"] = True  # (1.527: every template of his is a lot of its own, never "already in")
    if action in ("exit", "reduce", "stop", "cancel", "tp", "move_trigger") and not out["full"] and len(every) > 1:
        syms = every  # (1.527: two instruments named anywhere in an exit / a stop: not understood, below)
    if not syms and context and action in ("exit", "reduce", "cancel", "stop", "tp", "move_trigger", "unclear"):
        syms = [context]
        out["assumed"] = context
    if not syms:
        if action in ("enter", "flip") or out["detailed"] or (action is None and any(
                out[k_] for k_ in ("stop", "stop_pts", "stop_pct", "tp", "tp_pts", "risk_pct", "trigger", "size"))):
            out.update(kind="unclear", no_symbol=True, review=NO_SYMBOL)
        elif action in ("exit", "reduce", "cancel", "stop", "tp", "move_trigger", "unclear"):
            # (1.527, the owner: an exit naming no instrument goes only when exactly one of his is open; else not understood)
            out.update(kind="unclear", review="יציאה / סטופ בלי נכס, ויותר מנכס אחד פתוח (או אף אחד): לא ברור על מה")
            if action != "unclear":
                out["exitish"] = True
        return out
    # (1.512: "נסדק יש לסגור שורט, מעדיף להתמקד בזהב": a way out of the one he leaves; the one he turns to is never it)
    focus = re.search(r"(?:להתמקד|מתמקד|נתמקד|אתמקד|מתמקדים)\s+ב", t)
    if len(syms) > 1 and focus and action in ("exit", "reduce", "cancel", "stop") and not out["detailed"]:
        turned = (tickers(t[focus.end():]) or [None])[0]
        left = [x for x in syms if x != turned]
        if turned and len(left) == 1:
            syms = left
    out["symbol"] = syms[0]
    out["asset"] = "future" if syms[0] in FUTURES else "stock"
    u = PROXY_ALIAS.get(syms[0], syms[0])
    if u in PROXIES:  # (traded through its ETF; his levels stay the underlying's: 1.493)
        out.update(symbol=PROXIES[u][0], asset="proxy", underlying=u, under_symbol=PROXIES[u][1])
    if len(syms) > 1 and (not out["detailed"] or (action in ("exit", "reduce", "stop") and not out["full"])):
        out.update(kind="unclear", symbols=syms, review=out.get("review") or "כמה נכסים בהודעה")
        if action in ("exit", "reduce", "stop"):
            out["exitish"] = True
        return out
    if action in ("exit", "reduce", "stop", "cancel", "tp") or (action == "unclear" and (close or part_v or stop_v)):
        out["exitish"] = True  # (an exit / a stop word: a not-understood one tightens, never exits: 1.527)
    out["kind"] = action or ("enter" if out["detailed"] else "unclear")
    if out["kind"] == "unclear" and not out.get("review"):
        out["review"] = "לא ברור מה לעשות"
    if out["kind"] == "enter" and not out["side_said"] and not QUICK_IN.search(WHO_IN.sub(" ", tn)):
        # (1.527: no side of his and no entry word of his ("זהב שורת" + his template, a typo): never a default long)
        out.update(kind="unclear", review="אין כיוון (לונג / שורט) בהודעה")
    elif out["kind"] == "enter" and not out["side_said"] and SIDE_OTHER.search(t):
        # (1.520, the chaos review: "השורט שלי בזהב, מוסיף" / "עוברים להשורט": a side word not his own form is never a
        #  default long)
        out.update(kind="unclear", review="הכיוון לא ברור מההודעה")
    return out


def describe(p):
    """What a parsed message means, in a line of Hebrew (for the page and the notes)."""
    if p["kind"] == "info":
        return ("מידע: הכניסה שלו שחיכתה למחיר לא נתפסה (בוטלה אצלנו)" if p.get("note") == "not_caught"
                else "מידע / עדכון: לא איתות")
    sym = p.get("symbol") or "?"
    if p.get("asset") == "proxy":  # ("ביטקוין → BITX"; his levels in bitcoin's price: 1.493)
        sym = f"{PROXY_NAMES.get(p['underlying'], p['underlying'])} → {sym}"
    size = {2.0: "כמות כפולה", 1.0: "כמות מלאה", 0.5: "חצי כמות", 0.25: "כמות קטנה"}.get(p.get("size")) or (
        "שליש כמות" if p.get("size") and abs(p["size"] - 1 / 3) < 1e-6 else "שני שליש" if p.get("size") and abs(p["size"] - 2 / 3) < 1e-6 else None)
    trig = p.get("trigger")
    who = f"המחיר של {PROXY_NAMES.get(p['underlying'], p['underlying'])}" if p.get("asset") == "proxy" else "המחיר"
    when = f" כש{who} {'עובר את ' if trig['dir'] == 'above' else 'יורד מתחת ל-'}{trig['price']:g}" if trig else ""
    if p.get("no_symbol"):
        nums = [f"סיכון {p['risk_pct']:g}%" if p.get("risk_pct") else "", _his_stop_words(p),
                f"יעד {p['tp'] or p['tp_pts']:g}" if p.get("tp") or p.get("tp_pts") else ""]
        return f"כניסה בלי סימבול ({' · '.join(x for x in nums if x) or 'בלי מספרים'}): {NO_SYMBOL}"
    if p["kind"] == "unclear":  # (1.528, the owner: never opens, never tightens: only the urgent mail)
        return (f"❓ לא הובן · {', '.join(p.get('symbols') or [sym])}: {p.get('review') or 'לא ברור מה לעשות'}"
                + " · לא נעשה כלום, נשלח מייל")
    said = f" (הסימבול מההודעה הקודמת שלו: {PROXY_NAMES.get(p['assumed'], p['assumed'])})" if p.get("assumed") else ""
    if p["kind"] == "cancel":
        side = (" השורט" if p["side"] == "short" else " הלונג") if p.get("side_said") else ""
        return f"ביטול{side} ב-{sym}: מה שעוד לא נשלח מבוטל (פוזיציה שכבר נכנסה לא נסגרת לבד){said}"
    sc = p.get("scope") or {}
    whose = ("" if not sc else " (" + ", ".join(x for x in (
        "השורטים" if sc.get("side") == "short" else "הלונגים" if sc.get("side") == "long" else "",
        "שנכנסה בטריגר" if sc.get("via_trigger") else "", "ההוספות" if sc.get("adds") else "", "מאתמול" if sc.get("yesterday") else "",
        "משבוע שעבר" if sc.get("before_week") else "", "שברווח" if sc.get("in_profit") else "",
        "שבהפסד" if sc.get("losers") else "") if x) + ")")
    whose = "" if whose == " ()" else whose
    if p["kind"] == "move_trigger":
        return f"הטריגר שלו ב-{sym} זז ל-{p.get('trigger_to') or 0:g}{said}"
    if p["kind"] == "tp":
        return (f"ביטול היעד ב-{sym}" if p.get("tp_off") else f"יעד חדש ב-{sym}: {p.get('tp_to') or 0:g}") + whose + said
    if p["kind"] == "flip":
        side = "שורט" if p["side"] == "short" else "לונג"
        return (f"היפוך ל{side} ב-{sym}: יוצאים מהצד השני" + (" (במילים של יציאה: בלי כניסה)" if p.get("close_only")
                                                            else ", ואז נכנסים") + said)
    if p["kind"] == "exit" and p.get("stopped"):
        return f"הסטופ שלו נתפס בעסקה האחרונה ב-{sym}: יוצאים ממנה{said}"
    if p["kind"] == "exit" and p.get("count"):
        if sc.get("which") == "lastn":
            return f"סגירת {p['count']} העסקאות האחרונות שלו ב-{sym}{whose}{said}"
        return f"סגירת {p['count']} עסקאות שלו ב-{sym} (החדשות שבהן; פחות פתוחות: לא נעשה כלום){whose}{said}"
    if p["kind"] == "exit" and sc.get("which") == "one":
        return f"סגירת העסקה שלו ב-{sym}{whose} (רק אם יש בדיוק אחת כזו){when}{said}"
    if p["kind"] == "exit" and p.get("last"):
        return f"סגירת העסקה האחרונה שלו ב-{sym} בלבד{when}{said}"
    if p["kind"] == "exit" and p.get("first"):
        return f"סגירת {'העסקה הראשונה' if p['first'] == 1 else str(p['first']) + ' העסקאות הראשונות'} שלו ב-{sym}{when}{said}"
    if p["kind"] == "stop":
        mv = p.get("move") or {}
        far = (f"ל-{mv['level']:g}" if mv.get("level") else "לכניסה שלו" if not mv.get("pts") else
               f"{mv['pts']:g} נקודות {'מעל ' if mv.get('dir') == 'above' else 'מתחת ל' if mv.get('dir') == 'below' else 'ברווח מ' if mv.get('dir') == 'profit' else 'בהפסד מ'}הכניסה שלו")
        which = mv.get("which")
        w_, n_ = sc.get("which") or "all", int(sc.get("n") or 1)
        whose = ("בעסקה האחרונה שלו" if which == "last" or w_ == "last" else
                 f"ב-{n_} העסקאות הראשונות שלו" if w_ == "first" or isinstance(which, (list, tuple)) else
                 f"ב-{n_} העסקאות האחרונות שלו" if w_ == "lastn" else
                 f"ב-{n_} העסקאות החדשות שלו" if w_ == "count" else
                 "בעסקה שלו (רק אם יש בדיוק אחת כזו)" if w_ == "one" else "בכל העסקאות הפתוחות שלו") + (whose if w_ == "all" or w_ == "one" else "")
        return f"הזזת הסטופ ב-{sym}: {far}, {whose}{said}"
    if p["kind"] == "exit":
        return f"יציאה מלאה מ-{sym}{whose}{when}{said}"
    if p["kind"] == "reduce" and p.get("part"):
        part = {0.5: "חצי", 0.25: "רבע"}.get(p["part"]) or ("שליש" if abs(p["part"] - 1 / 3) < 1e-6 else "שני שליש" if abs(p["part"] - 2 / 3) < 1e-6 else f"{p['part']:.0%}")
        # (1.532: "חצי מהעסקה האחרונה": of his last lot only, said so; never "of each")
        w_, n_ = sc.get("which") or "all", int(sc.get("n") or 1)
        of = ("מהעסקה האחרונה שלו" if w_ == "last" else
              ("מהעסקה הראשונה שלו" if n_ == 1 else f"מ-{n_} העסקאות הראשונות שלו") if w_ == "first" else
              f"מ-{n_} העסקאות האחרונות שלו" if w_ == "lastn" else f"מ-{n_} העסקאות החדשות שלו" if w_ == "count"
              else "מהעסקה שלו (רק אם יש בדיוק אחת כזו)" if w_ == "one" else "מכל עסקה שלו")
        return f"סגירה של {part} {of} ב-{sym}{whose}{when}{said}"
    if p["kind"] == "reduce":
        return f"הקטנה של {sym}{' ל' + size if size else ' (לחצי)'}{when}{said}"
    side = "שורט" if p["side"] == "short" else "לונג"
    bits = [f"{side} {sym}" + (" · הוספה (עסקה נפרדת)" if p.get("add") else ""),
            size or "כמות מלאה"]
    if p.get("risk_pct"):  # (his, said only: since 1.522 the size is the owner's sum a trade)
        bits.append(f"(הסיכון שלו {p['risk_pct']:g}%)")
    if _his_stop_words(p):  # (1.520, the owner: his stop is where the trailing stop starts, and it trails at his distance)
        bits.append(_his_stop_words(p) + ", נגרר מהמרחק שלו")
    if p.get("tp") or p.get("tp_pts"):
        bits.append(f"יעד {p['tp']:g}" if p.get("tp") else f"יעד {p['tp_pts']:g} נקודות")
    if p.get("asset") == "proxy" and any(p.get(k) for k in ("stop", "stop_pts", "stop_pct", "tp", "tp_pts")):
        bits.append(f"המחירים של {PROXY_NAMES.get(p['underlying'], p['underlying'])}")
    if not _his_stop_words(p):
        bits.append("סטופ נגרר")
    return " · ".join(bits) + when


def _his_stop_words(p):
    return (f"סטופ {p['stop']:g}" if p.get("stop") else f"סטופ {p['stop_pts']:g} נקודות" if p.get("stop_pts")
            else f"סטופ {p['stop_pct']:g}%" if p.get("stop_pct") else "")


class Retry(ValueError):
    """A queued or armed signal that couldn't go now for a reason that passes (1.496): tried again a minute later."""


class NoGateway(Retry):
    """No connection to IBKR to send on."""


class NoPrice(Retry):
    """No fresh price of the ETF / the stock / the underlying (a CME pause, a weekend, Yahoo down)."""


DEAD = ("Cancelled", "ApiCancelled", "Inactive")
WORKING = ("PreSubmitted", "Submitted", "PendingSubmit", "ApiPending")


class Mentor:
    """The mentor's signals in the owner's account, through Atlas' IBKR connection and records."""
    KEEP = 300  # messages kept
    # (1.512: the same text again within this is the relay's second notification; later, his own again: "עסקה אחרונה יש
    #  לסגור" at 10:05 and at 11:34 on 04.12.2026 closed two trades, and a day's window threw the second away)
    DEDUPE = 120
    MAX_LOTS = 3  # (1.510) his lots open in one instrument at most; more is skipped, said (1.527: never waits)
    # (1.512, the owner, 04.12.2026: no cap on his new lots a day: MAX_LOTS_DAY is gone)
    RATIO_EVERY = 1800  # (1.512) seconds between two measures of an underlying's ratio to its live fund (UNDER_LIVE)
    GO_RETRY = 300  # (1.512) seconds an entry to go now is tried again when it has no price yet (was: an error at once)
    WAIT = 3600  # seconds a signal waits for the owner's yes ("באישור שלי" only, 1.527; then it's stale)
    TRIGGER_DAYS = 3  # (one armed before 1.527: since, his pending order ends with his trading day, day_end)
    CONTEXT = 1800  # seconds his last symbol is what a message without one is about
    MAX_UNITS = 2.0  # (double, at most)
    POLL = 15  # seconds between two reads of an armed signal's price from Yahoo (an underlying's; a stock's outside the session)
    POLL_EVERY = 5  # seconds between two looks of poll() (its own thread looks every second)
    UNDER_STALE = 900  # seconds an underlying's price may be old (Yahoo's futures are a few minutes late)
    BUFFER = 0.005  # a marketable limit outside the session: this far past the ask (a buy) / the bid (a sale)
    WIDE = 0.02  # an ask / a bid further than this from the last price is not taken for the market's (a thin pre-market)
    BETA_DAYS = 60  # trading days of daily returns the beta is measured on
    QUEUED = "השוק סגור עכשיו: יישלח לבד כשהפרה-מרקט נפתח (04:00 ניו יורק)"
    RETRY_FOR = 3600  # seconds a queued / armed signal is tried again (no gateway, no fresh price; then an error, said)
    QUEUE_MAX = 72 * 3600  # seconds a queued signal may wait (1.496): an exit
    QUEUE_ENTRY_MAX = 6 * 3600  # and an entry (1.510, the chaos review: a Friday night's entry is not Monday's)
    HIS_PCT = (0.3, 25.0)  # (1.520) his stop's distance the trailing stop takes; tighter starts here, wider: the setting's (1.527)
    MOVED = 0.03  # a queued / armed entry is let go when the price moved this much since (his message; an armed one's level)
    HIS_FOR = 3  # (1.512) seconds the price stays past HIS stop before his trade is taken out (one stray tick isn't it)
    WATCH_FOR = 120  # seconds the price may stay past a position's stop (and its limit) before the watchdog takes it out
    RUNNING_MAX = 600  # seconds a signal may be "running" (more: a restart cut it; said)
    EXT_STUCK = 300  # seconds an exit limit outside the session may wait to fill (then cancelled; the stop stays)
    POST_EARLY = (17, 0)  # the evening's end on an early-close day, for the mentor (IBKR's after-hours then)

    def __init__(self, atlas):
        self.a = atlas
        self.lock = threading.Lock()
        self.uq = {}  # an underlying's last price: {Yahoo symbol: {"price", "ts" (its time), "read"}}
        self.yq = {}  # Yahoo's price of an ETF / a stock, read ahead outside the session: {symbol: {"price", "ts"}}
        self.read = {}  # {symbol: when its price was last read by poll()}
        self.ref_tried = {}  # {signal id: when its prices at arrival were last tried}
        self.breach = {}  # {symbol: since when its price is past its stop (the watchdog)}
        self.his_breach = {}  # (1.512) {a trade's key: since when the price is past HIS stop}
        self.best = {}  # (1.522) {a trade's key: the best price seen since its entry (a long's highest, a short's lowest)}
        self.polled = 0.0
        self.ratio_try = {}  # (1.512) {underlying: when its ratio was last tried}
        self.his_skip = {}  # (1.512) {a trade's key: when his stop's exit found nothing to sell (not again for a minute)}
        self.ratio = {}  # (1.512) {underlying's Yahoo symbol: {"r": its price / its live fund's at one moment, "ts"}}
        self.fetch_at = fetch_at  # (a Yahoo symbol's price at a moment, from its minute bars; tests put their own)
        self.fetch = fetch_quote  # (the price now of a Yahoo symbol; tests put their own)
        self.fetch_daily = fetch_daily  # (its daily closes)
        from .mentor_book import Book
        self.book = Book(self)  # (1.527, stage 2: his mirror book, in the shadow: never an order)
        from .mentor_multi import Shadow
        self.multi = Shadow(atlas)  # (1.530: the multi-instrument splitter, in the shadow: never an order)
        from .mentor_relay import Relay
        self.relay = Relay(self)  # (1.531: the relay's heartbeat and canary: detection only, never a trade)
        from .mentor_night import Night
        self.night = Night(self)  # (1.533: his messages at night against the 04:00 order, in the shadow: never an order)

    def _off(self, x, S=None):
        """(1.590) off(x) while the owner's switch is on (mentor_gold_off, on by default)."""
        return off(x) and bool((S or self.a.settings()).get("mentor_gold_off", True))  # (gold first: no settings read)

    def _state(self):
        return self.a._get("mentor", {"msgs": [], "signals": {}})

    def _save(self, st):
        st["msgs"] = st["msgs"][-self.KEEP:]
        if len(st["signals"]) > self.KEEP:
            for k in sorted(st["signals"], key=lambda k: st["signals"][k]["ts"])[:len(st["signals"]) - self.KEEP]:
                st["signals"].pop(k)
        self.a._set("mentor", st)

    @classmethod
    def session(cls, now):
        """New York's session now: "pre" (4:00-9:30), "open" (9:30 to the close), "post" (the close to 20:00) or "closed"
        (the night, the weekend, a holiday), by the market's own calendar (its holidays and early closes). On an
        early-close day the evening ends at 17:00 for the mentor (1.496; Atlas' session_of unchanged)."""
        from .atlas import session_of
        from .marketdays import CLOSE, close_hm
        s = session_of(now)
        if s == "post":
            t = dt.datetime.fromtimestamp(now, a_ny())
            if close_hm(t.date()) != CLOSE and (t.hour, t.minute) >= cls.POST_EARLY:
                return "closed"
        return s

    def trail_pct(self):
        return float(self.a.settings().get("mentor_trail_pct") or 5.0)

    # ---------- in ----------
    def receive(self, text, author=None, source="inbox", msg_id=None, now=None, run=True):
        """A message from the mentor's channels: recorded, understood, and (by the settings) traded at once,
        armed on its price, queued for the pre-market, or left for the owner. The signal's record, with the prices of
        its arrival (ref; what is known now, the rest read by poll() within seconds)."""
        now = now or time.time()
        text = (text or "").strip()
        if not text:
            raise ValueError("הודעה ריקה")
        # (1.531: the relay's canary, back from the owner's own Discord server: recorded with its delay, and nothing else:
        #  never his message, never mailed, never traded, whoever its author)
        if self.relay.seen(text, now):
            return {"canary": True, "status": "canary", "what": None, "id": None}
        S = self.a.settings()
        who = (S.get("mentor_author") or "").strip()
        # (1.498; the owner's relay phone, 03.12.2026: on Android, Discord's notification of a server's message may carry the
        #  server or the channel as its title and the writer at the head of its text, "Raz Gamliel: ...". His name there is
        #  his: taken as the author, and cut from the text before it is read)
        head = re.match(r"\s*([^:\n]{1,60}?)\s*:\s+", text)
        if head and who and who.lower() in head.group(1).lower() and not (author and who.lower() in author.lower()):
            author, text = head.group(1).strip(), text[head.end():].strip()
            if not text:
                raise ValueError("הודעה ריקה")
        # (1.512: the same text again within DEDUPE seconds, its spaces aside, is the same message: the relay's second
        #  notification. Was a day, 1.510: 04.12.2026 his second "יש לסגור", hours after the first, was dropped. The relay's
        #  own id seen again is the same message within a day; one without an id gets its own, the time in it, so a text
        #  he writes again never takes the first one's record)
        h = hashlib.sha1(f"{author}|{' '.join(text.split())}".encode()).hexdigest()[:16]
        given = msg_id
        msg_id = msg_id or f"{h}-{int(now)}"
        with self.lock:
            st = self._state()
            if any((given and m["id"] == given and now - m["ts"] < 86400)
                   or (m.get("h", m["id"]) == h and now - m["ts"] < self.DEDUPE) for m in st["msgs"]):
                return {"duplicate": True, "id": msg_id}
            if msg_id in st["signals"]:
                msg_id = f"{msg_id}-{int(now)}"
            ctx = self._one_open(st, now, S)
            p = parse(text, ctx)
            if p.get("underlying") in PROXIES and p.get("symbol") == PROXIES[p["underlying"]][0]:
                # (1.579: gold in GLD while a lot of his is still in it, else GDX)
                p["symbol"] = self.etf_of(p["underlying"], None, S.get("ibkr_mode", "paper"), st)
            kids = self._split(text, p, S)  # (1.589: several instruments, each with its own clear words: or None)
            gold = self._off(p, S)  # (1.590, the owner: gold is off: his gold message ignored, never mailed, never traded)
            if kids and S.get("mentor_gold_off", True):
                rest = [d for d in kids["do"] if d["sym"] not in OFF_INST]
                for i, d in enumerate(d for d in kids["do"] if d["sym"] in OFF_INST):
                    self._off_book(st, {**parse(d["sub"]), "id": f"{msg_id}~g{i + 1}", "ts": now}, now)
                gold, kids = not rest, ({**kids, "do": rest} if rest else None)
            acts = []  # (1.589: the signals of a split message, each on its way as one of its own)
            # (a proxy's message is remembered by its underlying: his next line's price is bitcoin's, not BITX's)
            msg = {"id": msg_id, "h": h, "ts": now, "author": author, "text": text[:2000], "source": source, "kind": p["kind"],
                   "symbol": p.get("underlying") or p.get("symbol")}
            st["msgs"].append(msg)
            sig = {**p, "id": msg_id, "ts": now, "text": text[:600], "what": describe(p), "status": "info", "why": None,
                   "author": author}
            # (1.527, the owner: everything automatic, never waiting for him. A message not understood never opens: it
            #  tightens the trailing stops of what we hold in its instrument when it has an exit / a stop word, is mailed
            #  to him at once ("❓ לא הובן") and kept in a list. Pending orders arm; an exit, a reduce, a stop moved, a
            #  cancel never open a position)
            if author and who and who.lower() not in author.lower() and source == "inbox":
                sig.update(status="ignored", why=f"לא של {who}")
            elif gold:
                self._off_book(st, dict(sig), now)
                sig.update(status="ignored", why=OFF_WHY)
            elif p["kind"] == "info":
                if p.get("note") == "not_caught":
                    self._not_caught(st, sig, now, ctx)
            elif kids:
                # (1.589, the owner 17.12.2026: "נסדק יש לממש שליש מכל עסקה פתוחה / ביטקוין יש לממש שליש מכל עסקה פתוחה" was
                #  "clear, no reason not to handle it": the splitter's all-or-nothing reading, live. Each instrument a signal
                #  of its own (its own words, the same path as a message naming it alone); this one keeps them together)
                from .mentor_multi import describe as multi_describe
                # (the review: all or nothing to the end. A dry run first, on a copy of his book: one part not understood
                #  (his lots not read exactly: "2 עסקאות", one open) and none of the message is done, all of it mailed)
                trial = self._kids(copy.deepcopy(st), kids, now, S, msg_id, text, author)
                bad = [x for x in trial if x["status"] == "unclear"]
                if bad:
                    why = "פיצול: " + " · ".join(f"{x.get('underlying') or x.get('symbol')}: {x.get('why') or 'לא הובן'}" for x in bad)
                    sig.update(status="unclear", why=why, review=why)
                else:
                    sig.update(kind="multi", symbol=None, status="split", why=None, what=multi_describe(kids), kids=[])
                    for kid in self._kids(st, kids, now, S, msg_id, text, author):
                        st["signals"][kid["id"]] = kid
                        sig["kids"].append(kid["id"])
                        acts.append(kid)
            else:
                self._route(st, sig, p, now, S)
            if sig["status"] == "split":
                msg.update(kind="multi", symbol=", ".join(p.get("symbols") or []) or None)
            # (1.589, the review: a backstop to the dry run above: a part not understood after all is mailed at once, as
            #  one not understood, and listed)
            odd = [x for x in acts if x["status"] == "unclear"]
            if odd:
                sig["why"] = " · ".join(f"{x.get('underlying') or x.get('symbol')}: {x.get('why') or 'לא הובן'}" for x in odd)
            st["signals"][msg_id] = sig
            self._save(st)
            if sig["status"] == "unclear" or odd:  # (1.527: the list of what wasn't understood, his text as he wrote it)
                U = self.a._get("mentor_unclear", []) or []
                U.append({"id": msg_id, "ts": now, "text": text[:2000], "why": sig.get("why"), "symbol": sig.get("symbol"),
                          "tighten": bool(sig.get("tighten"))})
                self.a._set("mentor_unclear", U[-200:])
                if not odd:
                    try:  # (1.530: what the splitter WOULD do with it, kept for the owner's label: never an order)
                        self.multi.observe(msg_id, text, now)
                    except Exception as e:
                        log.warning("mentor multi: %s", e)
        split = sig["status"] == "split"
        if split:  # (1.589: the splitter's record keeps it too, for its card)
            try:
                self.multi.observe(msg_id, text, now)
            except Exception as e:
                log.warning("mentor multi: %s", e)
        name = sig.get("symbol") or (", ".join(PROXY_NAMES.get(x, x) for x in sig.get("symbols") or []) if split else None)
        if sig["status"] != "ignored":  # (a mail of it, by Atlas' mail settings: the owner, 02.11.2026)
            try:
                with self.a.mentor_mail_lock:
                    q = self.a._get("mentor_mails", []) or []
                    # (1.589: a split one waits as one sent to be done while any of its own is, then goes with all of theirs)
                    stat = ("go" if any(x["status"] in ("go", "running") for x in acts) else "split") if split else sig["status"]
                    q.append({"ts": now, "text": text[:2000], "author": author, "symbol": name,
                              "status": stat, "what": sig.get("what"), "why": sig.get("why"), "id": msg_id,
                              # (1.512, the owner: "every mail that needs my decision: approve / decline buttons in it")
                              "choices": self.choices(sig) if sig["status"] == "waiting" else None,
                              "urgent": sig["status"] == "unclear" or bool(odd)})  # (1.527: "❓ לא הובן" goes at once)
                    self.a._set("mentor_mails", q[-50:])
            except Exception as e:
                log.warning("mentor mail queue: %s", e)
        if sig["status"] not in ("info", "ignored"):
            self.a.note("mentor", f"🎓 המנטור: {name or ''}", f"{sig['what']}" + (f" · {sig['why']}" if sig.get("why") else ""), now=now)
        for x in acts or [sig]:  # (1.589: a split message's own signals, each as a message naming it alone)
            xid = x["id"]
            if x["status"] == "go" and run:
                threading.Thread(target=self.execute, args=(xid,), daemon=True, name="mentor-go").start()
            if x.get("auto_move") and x["status"] == "running":
                signals = dict(self._state()["signals"])
                if run:
                    threading.Thread(target=self._run_move, args=(xid, x, signals, None, now), daemon=True,
                                     name="mentor-stop").start()
            if x.get("auto_tp") and x["status"] == "running" and run:
                threading.Thread(target=self._run_tp, args=(xid, x, now), daemon=True, name="mentor-tp").start()
            if x.get("tighten") and run:
                threading.Thread(target=self._run_tighten, args=(xid, x, now), daemon=True, name="mentor-tighten").start()
        for x in acts or [sig]:
            if x["status"] != "ignored" and getattr(self, "book", None) is not None:
                # (1.527, stage 2: the mirror book's reading of it, in the shadow: never an order. The chaos review: after the
                #  order's threads are on their way (its first seeding replays every message kept), never before them)
                try:
                    self.book.observe(dict(x), now)
                except Exception as e:
                    log.warning("mentor book: %s", e)
        # (1.517, the owner's yes 06.12.2026: a video he links is kept for the tab's "his plan" card, INFORMATION only:
        #  after the order's thread is on its way, in memory (its own thread stores it); nothing of it ever comes back
        #  into a message's reading or any order)
        if sig["status"] != "ignored" and getattr(self.a, "videos", None) is not None:
            try:
                self.a.videos.queue(text, now, msg_id)
            except Exception as e:
                log.warning("mentor videos queue: %s", e)
        return sig

    def _split(self, text, p, S):
        """(1.589, the owner 17.12.2026: "לבנות מיד את היכולת להבין 2 נכסים בהודעה אחת") A message parse() left not
        understood for naming several instruments, read by the splitter (mentor_multi.would): its actions, each an exit /
        a reduce / a stop / a cancel / a target / a trigger moved of one instrument in its own words, or None. All or
        nothing: one red flag anywhere (an entry, a condition, an exclusion, his past, a question, both sides, a word that
        binds to no instrument...) and the whole message is mailed as before. Never an entry."""
        if not S.get("mentor_multi_live", True) or p.get("kind") != "unclear" or not p.get("symbols"):
            return None
        from .mentor_multi import EXEC, is_multi, would
        try:
            if not is_multi(text, p):
                return None
            w = would(text)
        except Exception as e:
            log.warning("mentor split: %s", e)
            return None
        if w["mail"] or not w["do"] or any(d["kind"] not in EXEC for d in w["do"]):
            return None
        for d in w["do"]:  # (each part read alone must say the same: its instrument, its kind)
            q = parse(d["sub"])
            if q["kind"] != d["kind"] or PROXY_ALIAS.get(q.get("underlying") or q.get("symbol"), q.get("underlying") or q.get("symbol")) != d["sym"]:
                return None
        return w

    def _off_book(self, st, sig, now):
        """(1.590, the expert review) His gold exit / reduce / flip, ignored, still marks his book: his gold lots closed
        there (no order, nothing mailed), so his later bare "יש לסגור" is never "more than one open" for ten days."""
        try:
            if sig.get("kind") in ("exit", "reduce") and not sig.get("trigger") and sig.get("symbol"):
                self._pick(st, sig, now)
            elif sig.get("kind") == "flip" and sig.get("symbol"):
                self._flip_mark(st, sig, now)
        except Exception as e:
            log.warning("Mentor: gold book: %s", e)

    def _kids(self, st, w, now, S, msg_id, text, author):
        """(1.589) A split message's signals, one an instrument, each in its own words, routed in st as one of its own."""
        out = []
        for i, d in enumerate(w["do"]):
            q = parse(d["sub"])
            if q.get("underlying") in PROXIES and q.get("symbol") == PROXIES[q["underlying"]][0]:
                q["symbol"] = self.etf_of(q["underlying"], None, S.get("ibkr_mode", "paper"), st)
            kid = {**q, "id": f"{msg_id}~{i + 1}", "ts": now, "text": text[:600], "what": describe(q), "status": "info",
                   "why": None, "author": author, "parent": msg_id, "words": d["sub"][:300]}
            self._route(st, kid, q, now, S)
            out.append(kid)
        return out

    def _route(self, st, sig, p, now, S):
        """A signal of his, understood, on its way: what the settings and the market's session make of it (sig updated in
        place). (1.589: a message's own signal, or one instrument's of a message naming several)"""
        if p["kind"] == "unclear":
            # (1.528, the owner: "להסיר את הידוק הסטופ ורק לשלוח מייל": nothing is done, only the urgent mail)
            sig.update(status="unclear", why=p.get("review") or "לא ברור מה לעשות")
        elif p["asset"] == "future":
            sig.update(status="unsupported", why="חוזה בלי קרן: עוד לא נכנסים אוטומטית (זהב, כסף, ביטקוין, "
                       "אתריום, נאסד\"ק, S&P, דאו, ראסל ונפט כן, דרך ה-ETF)")
        elif p["kind"] == "cancel":  # (1.510: whatever the settings; it only ever takes off)
            sig.update(self._cancel(st, sig, now, S))
        elif p["kind"] == "move_trigger":
            sig.update(self._move_trigger(st, sig, now))
        elif p["kind"] in ("exit", "reduce") and not p["trigger"] and self._pick(st, sig, now):
            pass  # (his named lots: none open in his book, or not sent yet (cancelled here): said in sig)
        elif not S.get("mentor_on", True):
            sig.update(status="off", why="המסחר לפי המנטור כבוי בהגדרות")
        elif (p["kind"] == "enter" or (p["kind"] == "flip" and not p.get("close_only"))) and not S.get("mentor_auto", True):
            # (the owner's own setting, "באישור שלי": his entries wait for him; exits and stops go by themselves)
            sig.update(status="waiting", why="מצב 'באישור שלי': ממתין לאישור שלך")
        elif p["kind"] == "stop" and self._named_lots(st["signals"], sig, now)[1]:
            # (1.532: the lots it names not read exactly (N said, another number open; one named, more fit): mailed)
            why = self._named_lots(st["signals"], sig, now)[1]
            sig.update(status="unclear", why=why, review=why)
        elif p["kind"] == "stop":
            # (1.522 / 1.527, the owner: "fix or raise the stop when he writes it", automatic, at IBKR too; a side not
            #  said is the loss side (his next "STOPים לכניסה" is a tightening), and only ever closer)
            sig.update(status="running", why="הזזת סטופ: אוטומטית", started=now, auto_move=True)
        elif p["kind"] == "tp":
            sig.update(status="running", why="היעד שלו: אוטומטית", started=now, auto_tp=True)
        elif p["trigger"] and p["kind"] in ("enter", "flip"):
            # (1.527: a trigger, a limit, "מעל / פריצה": armed, never at the market; off at his trading day's end (17:00
            #  New York, the futures' daily close) or at his "לא נתפס")
            sig.update(status="armed", expires=self.day_end(now))
        elif p["trigger"] and p["kind"] in ("exit", "reduce"):
            # ("XLAB מתחת 3.8 אסגור": his exit at his price, as before; 1.527, the chaos review: off at his trading
            #  day's end too, as his pending entries)
            sig.update(status="armed", expires=self.day_end(now))
        elif self.session(now) == "closed":
            sig.update(status="queued", why=self.QUEUED)
        else:
            sig.update(status="go")
        if p["kind"] == "flip" and sig["status"] != "ignored":
            self._flip_mark(st, sig, now)
        if sig.get("symbol") and sig["status"] not in ("info", "ignored", "unsupported"):
            sig["ref"] = self._ref_now(sig, now)
        if sig.get("symbol") and p["kind"] == "enter" and sig["status"] != "ignored":
            self._supersede(st, sig, now)

    NUMBERS = ("stop", "stop_pts", "stop_pct", "tp", "tp_pts", "risk_pct")

    # ---------- the owner's decision, in the mail (1.512) ----------
    def choices(self, sig):
        """The buttons a waiting signal's mail carries: [(choice, label)]. An unclear entry: its side said by the owner,
        never a default (a stop's words approved were a full-size long until 1.512). His stop moved with no side of his
        entry said: the two readings, each with its level."""
        k = sig.get("kind")
        if k == "unclear":
            if sig.get("no_symbol") or sig.get("symbols"):
                return [("no", "דלג")]
            if sig.get("asset") != "proxy":  # (1.522: a stock's short isn't supported: no button for it)
                return [("long", "כניסה לונג"), ("no", "דלג")]
            return [("long", "כניסה לונג"), ("short", "כניסה שורט"), ("no", "דלג")]
        if k == "stop":
            mv = sig.get("move") or {}
            if mv.get("pts") and not mv.get("dir"):
                return [("toward", f"סטופ {mv['pts']:g} נק' לכיוון הרווח מהכניסה"), ("away", f"סטופ {mv['pts']:g} נק' לכיוון ההפסד מהכניסה"),
                        ("no", "דלג")]
            return [("yes", "אשר את הזזת הסטופ"), ("no", "דלג")]
        if k == "cancel":
            return [("yes", "סגור את הפוזיציה"), ("no", "השאר")]
        return [("yes", "בצע"), ("no", "דלג")]

    def ask(self, sig, now):
        """A signal that came to wait for the owner after its arrival (the caps, a cancel after we were in): its mail with
        the buttons."""
        try:
            with self.a.mentor_mail_lock:
                q = self.a._get("mentor_mails", []) or []
                q.append({"ts": now, "text": sig.get("text") or "", "author": sig.get("author"), "symbol": sig.get("symbol"),
                          "status": "waiting", "what": sig.get("what"), "why": sig.get("why"), "id": sig["id"],
                          "choices": self.choices(sig)})
                self.a._set("mentor_mails", q[-50:])
        except Exception as e:
            log.warning("mentor ask mail: %s", e)

    def outcome(self, sig_id):
        """(1.530, item D) What the system did with his message, now, in a line of Hebrew for its mail: (status, text).
        Per order: the symbol, long / short, the shares, the fill or the limit, his stop and our trailing %, the target;
        an armed one: at what price of his, until when; nothing done: why."""
        sig = self._state()["signals"].get(sig_id)
        if not sig:
            return None, ""
        st, r, k = sig.get("status"), sig.get("result") or {}, sig.get("kind")
        side = lambda s: "שורט" if s == "short" else "לונג"
        if st == "split":  # (1.589: a message of several instruments: each one's, together)
            res = [(self._state()["signals"].get(x) or {}) for x in sig.get("kids") or []]
            res = [(PROXY_NAMES.get(x.get("underlying"), x.get("underlying") or x.get("symbol") or ""), *self.outcome(x["id"]))
                   for x in res if x.get("id")]
            sts = {x[1] for x in res}
            agg = next((y for y in ("running", "go") if y in sts), None) or ("done" if sts == {"done"} else "split")
            return agg, " | ".join(f"{n}: {o}" for n, _, o in res)
        if st in ("go", "running", "queued"):
            return st, ("עדיין בביצוע" if st != "queued" else self.QUEUED)
        if st == "armed":
            tr = sig.get("trigger") or {}
            px = tr.get("price")
            kw = {"exit": "יציאה", "reduce": "צמצום", "stop": "הזזת סטופ", "cancel": "ביטול"}.get(k, k)
            return st, (f"ממתין: {'כניסה ' + side(sig.get('side')) if k in ('enter', 'flip') else kw} {sig.get('symbol') or ''}"
                        + (f" כשהמחיר של {PROXY_NAMES.get(sig.get('underlying'), sig.get('underlying') or sig.get('symbol'))} "
                           f"({'במחירים שלו' if (sig.get('ref') or {}).get('basis') == 'his' else 'במחיר הנוכחי'}) "
                           f"{'עולה ל' if tr.get('dir') == 'above' else 'יורד ל'}-{px:g}" if px else "")
                        + (f", עד {self._hm(sig['expires'])} (ניו יורק)" if sig.get("expires") else ""))
        if st in ("skipped", "error", "off", "expired", "unsupported", "unclear", "info", "waiting"):
            return st, ("לא בוצע" if st not in ("info", "waiting") else "") + (f": {sig.get('why')}" if sig.get("why") else "")
        if st != "done":
            return st, sig.get("why") or ""
        if r.get("order"):  # (an entry: its order, as IBKR has it now)
            o = (self.a._get("ibkr", {"orders": {}}) or {}).get("orders", {}).get(r["order"]) or {}
            qty = o.get("filled") or r.get("qty")
            px = (f"מולא ב-{o['entry']:g}" if o.get("status") == "open" and o.get("entry")
                  else f"לימיט {r['limit']:g}" if r.get("limit") else f"מחיר {r.get('price'):g}" if r.get("price") else "")
            stop = sig.get("stop") or sig.get("stop_pts")
            bits = [f"בוצע: {side(r.get('side') or sig.get('side'))} {sig.get('symbol')}", f"{qty} מניות" if qty else "", px,
                    (f"סטופ {stop:g} שלו" if stop else "סטופ") + (f", אצלנו נגרר {r['trail_pct']:g}%" if r.get("trail_pct") else "")
                    + (f" ({r['stop']:g})" if r.get("stop") else ""),
                    f"יעד {r['target']:g}" if r.get("target") else "",
                    {"sent": "ממתין למילוי באינטראקטיב", "open": "פתוח"}.get(o.get("status"), o.get("status") or "")]
            return st, " · ".join(b for b in bits if b)
        if "sold" in r or "cancelled" in r:
            return st, (f"בוצע: {sig.get('symbol') or ''} · נמכרו {r.get('sold') or 0} מניות"
                        + (f" · בוטלו {r['cancelled']} ממתינות" if r.get("cancelled") else "")
                        + (f" · {sig['why']}" if sig.get("why") else ""))
        return st, "בוצע" + (f": {sig['why']}" if sig.get("why") else "")

    def _hm(self, ts):
        return dt.datetime.fromtimestamp(ts, a_ny()).strftime("%H:%M")

    def _cancel(self, st, sig, now, S):
        """His cancel (1.510; 04.12.2026, "זהב ביטול שורט" five minutes after the short, while it waited for the
        pre-market, and the short went at 04:00 all the same): his entries in the symbol (of the side he names) not sent
        yet, cancelled now, so the queue never sends them. An entry of ours at IBKR not filled yet: cancelled there
        (execute, "go"). (1.527, the owner: a cancel never closes a lot already filled: it stays, under its stop, and
        nothing waits for him.) The signal's status and why."""
        n = 0
        for s in st["signals"].values():
            if (s.get("kind") in ("enter", "flip") and s.get("symbol") == sig["symbol"] and s["status"] in UNSENT
                    and s["id"] != sig["id"] and s["ts"] <= now and (not sig.get("side_said") or s.get("side") == sig["side"])):
                s.update(status="cancelled", why=f"בוטל בהודעה שלו ({self._hm(now)} ניו יורק)", cancelled_by=sig["id"])
                n += 1
        sig["unsent"] = n
        mine = self._side(self._orders(self.a._get("ibkr", {"orders": {}}), sig["symbol"], S.get("ibkr_mode", "paper")), sig)
        said = f"בוטלו {n} איתותים שלו שעוד לא נשלחו" if n else ""
        if any(o["status"] == "sent" for o in mine):  # (at IBKR, not filled yet: cancelled there now)
            return {"status": "go", "why": said or None}
        if mine:
            return {"status": "done" if n else "skipped", "why": (said + ". " if said else "") + self._held_why(mine)}
        return {"status": "done", "why": said} if n else {"status": "skipped", "why": "אין מה לבטל: אין איתות שלו שממתין ואין פוזיציה"}

    @staticmethod
    def _side(recs, sig):
        return [o for o in recs if not sig.get("side_said") or (o.get("side") or "long") == sig["side"]]

    @staticmethod
    def _held_why(held):
        n = sum(o.get("filled") or 0 for o in held if o["status"] == "open")
        return f"ביטול אחרי שכבר נכנסנו ({n:g} מניות): ביטול לא סוגר עסקה שהתמלאה, היא נשארת עם הסטופ שלה"

    # ---------- his lots, by his messages (1.527) ----------
    LOT_DAYS = 10  # days a lot of his is taken to be open with no word of his on it (his stop may have taken it silently)

    def etf_of(self, u, st_ib=None, mode=None, st=None, exclude=None):
        """(1.579) The fund his underlying `u` is traded through now: today's (PROXIES), unless a fund it was traded
        through before (PROXIES_OLD) still holds a lot of his, or an entry of his on its way in (sent at IBKR, or armed /
        queued / going here): then that one, so what was opened in it is closed in it, never left behind."""
        new = PROXIES[u][0]
        old = [e for e, (uu, _, _) in PROXIES_OLD.items() if uu == u and e != new]
        if not old:
            return new
        st_ib = st_ib or self.a._get("ibkr", {"orders": {}})
        mode = mode or self.a.settings().get("ibkr_mode", "paper")
        for o in st_ib["orders"].values():
            if (o.get("strategy") == "mentor" and o.get("symbol") in old and o.get("mode", "paper") == mode
                    and o["status"] in ("sent", "open")):
                return o["symbol"]
        sigs = (st if st is not None else self._state())["signals"].values()
        for x in sigs:
            if (x.get("kind") in ("enter", "flip") and x.get("symbol") in old and x.get("id") != exclude
                    and x.get("status") in UNSENT + ("running", "off")):
                return x["symbol"]
        return new

    def _one_open(self, st, now, S=None):
        """(1.527, the owner) The one instrument of his open now, or None (none, or more than one): an exit / a stop /
        a "not caught" naming no instrument is about it, and only then. His: our records of his (in, or on their way
        in), his entries armed / queued / on their way, and (the chaos review) his lots by his messages whatever ours
        did (_his_lots: a lot of his we skipped is still his, and an exit of his may be about it)."""
        S = S or self.a.settings()
        mode = S.get("ibkr_mode", "paper")
        names = set()
        for o in self.a._get("ibkr", {"orders": {}})["orders"].values():
            if (o.get("strategy") == "mentor" and o["status"] in ("sent", "open") and o.get("mode", "paper") == mode
                    and not o.get("exit_sent")):
                names.add((o.get("proxy") or {}).get("of") or o["symbol"])
        for x in st["signals"].values():
            if x.get("kind") in ("enter", "flip") and x["status"] in ("armed", "queued", "go", "running") and x.get("symbol"):
                names.add(x.get("underlying") or x["symbol"])
        for sym in {x["symbol"] for x in st["signals"].values() if x.get("kind") in ("enter", "flip") and x.get("symbol")}:
            lots = self._his_lots(st, sym, None, now)
            if lots:
                names.add(lots[-1].get("underlying") or sym)
        # (the mirror book's own lots are never read here: stage 2 decides nothing live)
        return next(iter(names)) if len(names) == 1 else None

    @staticmethod
    def day_end(now):
        """(1.527) His trading day's end after `now`: the next 17:00 New York on a weekday (the futures' daily close;
        Friday evening's is Monday's)."""
        t = dt.datetime.fromtimestamp(now, a_ny())
        d = t.replace(hour=17, minute=0, second=0, microsecond=0)
        if d <= t:
            d += dt.timedelta(days=1)
        while d.weekday() >= 5:
            d += dt.timedelta(days=1)
        return d.timestamp()

    def _his_lots(self, st, sym, side, now, exclude=None):
        """(1.527) His lots open in an instrument by his messages, oldest first: each entry of his (a template, an add, a
        flip, a quick line) that went in on his side (not cancelled, superseded, an armed one never reached), that no
        exit of his has closed since (his_closed), within LOT_DAYS. Whether ours went in or not: they are his."""
        out = []
        for x in st["signals"].values():
            if (x.get("kind") not in ("enter", "flip") or family(x.get("symbol")) != family(sym) or x["id"] == exclude or x["ts"] > now
                    or x["status"] in ("cancelled", "superseded", "ignored", "info", "unclear", "declined")
                    or (x.get("trigger") and x["status"] in ("armed", "expired")) or x.get("his_closed")
                    or now - x["ts"] > self.LOT_DAYS * 86400 or (side and (x.get("side") or "long") != side)):
                continue
            out.append(x)
        return sorted(out, key=lambda x: x["ts"])

    @staticmethod
    def _ny_day(ts):
        return dt.datetime.fromtimestamp(ts, a_ny()).date()

    @staticmethod
    def _his_week(ts):
        """His trading week (the futures open Sunday 18:00 New York: Sunday's evening is Monday's week)."""
        return (dt.datetime.fromtimestamp(ts, a_ny()) + dt.timedelta(hours=6)).isocalendar()[:2]

    @classmethod
    def _prev_days(cls, now):
        """(1.532) His "אתמול": his trading day before today (New York's), back to Friday on a Sunday or a Monday; never
        older (was: any day before today, last week's lots too)."""
        d = cls._ny_day(now)
        return {d - dt.timedelta(days=k) for k in range(1, {0: 3, 6: 2}.get(d.weekday(), 1) + 1)}

    def _select(self, lots, sc, now, trig, add):
        """(1.532) His lots (oldest first) an exit / a reduce / a stop names, by its scope; the live path's and the mirror
        book's both (trig / add: whether a lot went in on a trigger / was an add). (lots, why): why, not understood (N
        lots said and fewer open, or more open with a filter; one named and more than one fits): nothing done, mailed.
        N said with no first / last and more open: his newest N (1.531's reading, his real #39)."""
        if sc.get("via_trigger"):
            lots = [x for x in lots if trig(x)]
        if sc.get("adds"):
            lots = [x for x in lots if add(x)]
        if sc.get("yesterday"):
            prev = self._prev_days(now)
            lots = [x for x in lots if self._ny_day(x["ts"]) in prev]
        if sc.get("before_week"):
            lots = [x for x in lots if self._his_week(x["ts"]) < self._his_week(now)]
        w, n = sc.get("which") or "all", int(sc.get("n") or 1)
        if w in ("first", "lastn") and n > 1 and 0 < len(lots) < n:
            return [], f"כתב {n} עסקאות ולפי ההודעות שלו פתוחות רק {len(lots)}: לא ברור לאילו הוא מתכוון, לא נעשה כלום"
        if w == "count" and lots and len(lots) < n:
            return [], f"כתב {n} עסקאות ולפי ההודעות שלו פתוחות רק {len(lots)}: לא ברור לאילו הוא מתכוון, לא נעשה כלום"
        if w == "count" and len(lots) > n and any(sc.get(f) for f in ("via_trigger", "yesterday", "adds", "before_week",
                                                                      "in_profit", "losers")):
            return [], f"כתב {n} עסקאות מתוך {len(lots)} שמתאימות: לא ברור לאילו הוא מתכוון, לא נעשה כלום"
        if w == "one" and len(lots) > 1:
            return [], f"כתב עסקה אחת ולפי ההודעות שלו {len(lots)} מתאימות: לא ברור לאיזו הוא מתכוון, לא נעשה כלום"
        # (the chaos review of 1.532, his real #39 "שורט זהב 2 עסקאות יש לסגור" with 3 shorts of his open: N said with no
        #  first / last and more open is his newest N, as 1.531 read it)
        return (lots[-1:] if w == "last" else lots[:n] if w == "first" else lots[-n:] if w in ("lastn", "count") else lots), None

    def _named_lots(self, signals, sig, now):
        """(1.532) His lots a stop moved names, as an exit's: (lots, why)."""
        mv = sig.get("move") or {}
        sc = dict(sig.get("scope") or {})
        if mv.get("which") == "last" and (sc.get("which") or "all") == "all":
            sc["which"] = "last"  # ("STOP ל-..." fixing his last one)
        side = sc.get("side") or (sig.get("side") if sig.get("side_said") else None)
        his = self._his_lots({"signals": signals}, sig["symbol"], side, now, sig["id"])
        return self._select(his, sc, now, lambda x: bool(x.get("trigger")), lambda x: bool(x.get("add")))

    def _pick(self, st, sig, now):
        """(1.527) His exit / reduce: the lots of his it names ("lots": his messages' ids; our records carry them), by
        its scope: all, his last, his first N, N of them, the one that went in on a trigger, yesterday's, last week's, in
        profit / at a loss (those two at the price, when it goes). His book is marked (his_closed) at once. Those not sent
        yet: cancelled here. True when nothing more is to be done (said in sig)."""
        sc = sig.get("scope") or {"which": "all"}
        side = sc.get("side") or (sig.get("side") if sig.get("side_said") else None)
        lots, why = self._select(self._his_lots(st, sig["symbol"], side, now, sig["id"]), sc, now,
                                 lambda x: bool(x.get("trigger")), lambda x: bool(x.get("add")))
        if why:  # (1.532: never a guess: not understood, mailed at once)
            sig.update(status="unclear", why=why, review=why, exitish=True, lots=[])
            return True
        w = sc.get("which") or "all"
        plain = (w == "all" and not any(sc.get(f) for f in ("via_trigger", "yesterday", "before_week", "in_profit", "losers",
                                                            "adds")))
        sig["lots"] = [x["id"] for x in lots]
        sig["plain"] = plain  # (all of his in it: every lot of ours there too, ours with no lot of his left (orphans) as well)
        if w == "last" and lots:
            sig["lot"] = lots[-1]["id"]
        if not lots and not plain:
            sig.update(status="skipped", why="אין עסקה פתוחה שלו שמתאימה למה שכתב (לפי ההודעות שלו): לא נסגר כלום")
            return True
        filt = sc.get("in_profit") or sc.get("losers")
        for x in lots:
            if sig["kind"] == "exit" and not filt:
                x["his_closed"] = sig["id"]
            elif sig["kind"] == "reduce" and sig.get("part") and not filt:
                x["his_left"] = round((x.get("his_left") or 1.0) * (1 - sig["part"]), 4)
        unsent = [x for x in lots if x["status"] in UNSENT]
        if sig["kind"] == "exit":
            for x in unsent:
                x.update(status="cancelled", why=f"נסגרה בהודעה שלו לפני שנשלחה ({self._hm(now)} ניו יורק)", cancelled_by=sig["id"])
        if lots and len(unsent) == len(lots) and sig["kind"] == "exit" and not plain:
            sig.update(status="done", why=f"{len(unsent)} עסקאות שלו עוד לא נשלחו: בוטלו")
            return True
        return False

    def _flip_mark(self, st, sig, now):
        """(1.527) His flip ("יוצאים מהשורט ועוברים ללונג"): his lots of the other side closed in his book."""
        other = "long" if sig.get("side") == "short" else "short"
        for x in self._his_lots(st, sig["symbol"], other, now, sig["id"]):
            x["his_closed"] = sig["id"]
            if x["status"] in UNSENT:
                x.update(status="cancelled", why=f"נסגרה בהיפוך שלו לפני שנשלחה ({self._hm(now)} ניו יורק)", cancelled_by=sig["id"])

    def _not_caught(self, st, sig, now, ctx):
        """(1.527) His "הטריגר ... לא נתפס": his pending entries of that side, in the instrument he means (named, or the one
        of his open, or the only one armed), are off."""
        cands = [x for x in st["signals"].values() if x.get("kind") in ("enter", "flip") and x["status"] == "armed"
                 and x["ts"] < now and (not sig.get("side_said") or x.get("side") == sig["side"])]
        names = {x.get("underlying") or x.get("symbol") for x in cands}
        # (the chaos review: the instrument he names, and only it: never another one armed when his isn't; two named, none)
        said = {PROXY_ALIAS.get(x, x) for x in tickers(_norm(sig.get("text") or ""))}
        named = next(iter(said)) if len(said) == 1 else None
        if said:
            want = named if named in names else None
        else:
            want = ctx if ctx in names else next(iter(names)) if len(names) == 1 else None
        hit = [x for x in cands if (x.get("underlying") or x.get("symbol")) == want] if want else []
        for x in hit:
            x.update(status="expired", why=f"הוא כתב שלא נתפס ({self._hm(now)} ניו יורק)", expired_by=sig["id"])
        if hit:
            sig.update(status="done", why=f"הוא כתב שלא נתפס: {len(hit)} כניסות שלו שחיכו למחיר בוטלו")
        elif cands:
            sig["why"] = "לא נתפס: לא ברור איזו כניסה ממתינה (יותר מנכס אחד): נשארות עד סוף יום המסחר שלו"

    def _move_trigger(self, st, sig, now):
        """(1.527) His trigger moved ("הטריגר הוזז ל 3810"): his armed entries in the instrument (of his side, when said)
        wait for the new level."""
        to = sig.get("trigger_to")
        hit = [x for x in st["signals"].values() if x.get("kind") in ("enter", "flip") and x["status"] == "armed"
               and x.get("symbol") == sig["symbol"] and x["id"] != sig["id"]
               and (not sig.get("side_said") or x.get("side") == sig["side"])]
        if not to or not hit:
            return {"status": "skipped", "why": "אין כניסה שלו שממתינה למחיר בנכס הזה"}
        for x in hit:
            x["trigger"] = {**x["trigger"], "price": to, "moved_by": sig["id"]}
            x["what"] = describe(x)
        return {"status": "done", "why": f"{len(hit)} כניסות שלו ממתינות עכשיו ל-{to:g}"}

    def _held_now(self, st_ib, sym, mode, sig=None):
        recs = [o for o in self._orders(st_ib, sym, mode) if o["status"] == "open" and (o.get("filled") or 0) > 0]
        return self._side(recs, sig) if sig else recs

    # (1.527, the chaos review: a stop 0.5% from the price of a 2x fund was hit within the hour 74% of the time on BITX's
    #  real 5-minute bars, its median in 15 minutes. Never closer than the fund's own 30 minutes' range (today's bars,
    #  the median of its 30-minute windows), else these: the median of the daily medians on the funds' own 5-minute bars,
    #  03-09.12.2026 (BITX 1.66-3.76, TQQQ 0.94-1.66, GLD 0.23-0.52); never inside twice the spread)
    # (1.579: GDX 0.7, the median of its daily medians on Yahoo's 5-minute bars of 08-12.12.2026, 0.44-0.89; GLD's 0.23-0.52)
    FLOOR = {"BITX": 2.2, "ETHU": 2.1, "TQQQ": 1.2, "AGQ": 1.2, "SPXL": 0.9, "UDOW": 0.7, "TNA": 0.9, "USO": 0.5, "GLD": 0.3,
             "GDX": 0.7}
    FLOOR_LEV = 1.2  # (another fund of beta 2 or more, with no bars of today)
    LEVERAGED = {"SOXL", "SOXS", "SQQQ", "LABU", "LABD", "TECL", "FNGU", "NVDL", "TSLL", "CONL", "MSTU", "MSTX", "UPRO",
                 "SPXU", "TZA", "SDOW", "ZSL", "DUST", "NUGT", "JNUG", "BOIL", "KOLD", "UVIX", "UVXY", "YINN", "TMF", "TMV"}
    RANGE_BARS = 12  # (today's 5-minute bars at least, an hour, for the range to be read from them)

    def leveraged(self, sym):
        """A fund of beta 2 or more: a proxy's 2x / 3x, or a known leveraged fund."""
        fb = (proxy_of(sym) or (None, None))[1]
        return bool((fb and fb >= 2) or sym in self.LEVERAGED)

    def range30(self, sym, now=None):
        """The fund's typical 30 minutes' range now, in percent: the median of its 30-minute windows' (high - low) over
        today's 5-minute bars (Atlas' / IBKR's quote); None with fewer than RANGE_BARS of them."""
        q = self.a.quotes.get(sym) or {}
        bars = [b for b in (q.get("bars") or []) if len(b) >= 5 and b[2] and b[3] and b[4]][-78:]
        if len(bars) < self.RANGE_BARS:
            return None
        rs = sorted((max(b[2] for b in w) - min(b[3] for b in w)) / w[-1][4] * 100
                    for w in (bars[i:i + 6] for i in range(len(bars) - 5)))
        return rs[len(rs) // 2]

    def floor_pct(self, sym, price, q=None, now=None):
        """(1.527) The closest a stop of ours may be to the price, in percent: the fund's 30 minutes' range (else FLOOR /
        FLOOR_LEV / HIS_PCT's bottom), never inside twice the spread."""
        q = q if q is not None else (self.a.quotes.get(sym) or {})
        r = self.range30(sym, now)
        base = r if r is not None else self.FLOOR.get(sym, self.FLOOR_LEV if self.leveraged(sym) else self.HIS_PCT[0])
        spread = ((q["ask"] - q["bid"]) / price * 100 if price and q.get("ask") and q.get("bid") and q["ask"] > q["bid"]
                  else 0.0)
        return round(max(base, 2 * spread, self.HIS_PCT[0]), 2)

    def _trail_may(self, o, price, k):
        """The trailing stop's percent, and where IBKR's may be now (the record's stop isn't IBKR's live one: ib_async
        doesn't refresh a trail's stop; worked out from the best price seen since the entry, at its percent)."""
        tp = float(o.get("trail_pct") or self.trail_pct())
        seen = [x for x in (self.best.get(o["key"]), price, o.get("entry")) if x]
        best = max(seen) if k > 0 else min(seen)
        trailed = best * (1 - k * tp / 100)
        may = trailed if not o.get("stop") or (trailed - o["stop"]) * k > 0 else o["stop"]
        return tp, may

    def _tight_level(self, o, price, k, now):
        """(1.527, the chaos review) Where a lot's stop is tightened to (a message not understood, his level past the
        price or outside HIS_PCT): in profit, to its entry and the spread's room (breakeven); else half the trailing
        stop's distance now; never closer than floor_pct. (level, how said)."""
        q = self.a.quotes.get(o["symbol"]) or {}
        spread = q["ask"] - q["bid"] if q.get("ask") and q.get("bid") and q["ask"] > q["bid"] else 0.0
        floor = price * self.floor_pct(o["symbol"], price, q, now) / 100
        _, may = self._trail_may(o, price, k)
        e = o.get("entry")
        if e and (price - e) * k > 0:
            level, how = e + k * spread, "לנקודת הכניסה (ברווח)"
        else:
            level, how = price - k * max(0.0, (price - may) * k) / 2, "לחצי המרחק של הנגרר"
        if (price - level) * k < floor:
            level, how = price - k * floor, how + f", לא קרוב מ-{floor / price * 100:.2f}% מהמחיר"
        return _tick(level), how

    def _unclear_later(self, sig, now):
        """(1.527) A signal found not understood when it ran (his level outside HIS_PCT): in the list, and mailed at once."""
        try:
            U = self.a._get("mentor_unclear", []) or []
            U.append({"id": sig["id"], "ts": now, "text": (sig.get("text") or "")[:2000], "why": sig.get("why"),
                      "symbol": sig.get("symbol"), "tighten": False})
            self.a._set("mentor_unclear", U[-200:])
            with self.a.mentor_mail_lock:
                q = self.a._get("mentor_mails", []) or []
                q.append({"ts": now, "text": (sig.get("text") or "")[:2000], "author": sig.get("author"),
                          "symbol": sig.get("symbol"), "status": "unclear", "what": sig.get("what"), "why": sig.get("why"),
                          "id": sig["id"], "choices": None, "urgent": True})
                self.a._set("mentor_mails", q[-50:])
        except Exception as e:
            log.warning("mentor unclear: %s", e)

    def _run_tighten(self, sig_id, sig, now):
        """(1.527) A message not understood with an exit / a stop word on an instrument we hold: the trailing stops of
        our lots there tightened (never an exit), only ever closer: _tight_level (the chaos review: was 0.5% from the
        price, hit within the hour on BITX 74% of the time)."""
        try:
            done = self._tighten(sig, now)
        except Exception as e:
            done = {"why": f"{type(e).__name__}: {e}"[:300]}
        with self.lock:
            st = self._state()
            x = st["signals"].get(sig_id)
            if x is not None:
                x.update(tightened=done.get("why"), tightened_at=now)
                self._save(st)
        self.a.note("mentor", f"❓ המנטור · {sig.get('symbol')}", f"לא הובן: {done.get('why')}", now=now)
        return done

    def _tighten(self, sig, now):
        mode = self.a.settings().get("ibkr_mode", "paper")
        with self.a.ib_lock:
            st_ib = self.a._get("ibkr", {"orders": {}})
            # (his instruments in it: "זהב ונסדק יש לסגור הכל" tightens both)
            syms = [sig["symbol"]] + [self.etf_of(PROXY_ALIAS.get(x, x), st_ib, mode) if PROXY_ALIAS.get(x, x) in PROXIES else x
                                      for x in sig.get("symbols") or []]
            recs = [o for x in dict.fromkeys(syms) for o in self._held_now(st_ib, x, mode, sig)]
            if not recs:
                return {"why": f"אין לנו עסקאות שלו ב-{', '.join(dict.fromkeys(syms))}: לא הוזז כלום"}
            said, gw = [], None
            try:
                for o in recs:
                    q = self.a.quotes.get(o["symbol"])
                    price = q["price"] if q and now - q.get("ts", 0) <= 120 else None
                    if not price:
                        said.append(f"{o['symbol']}: אין מחיר עכשיו, לא הוזז")
                        continue
                    k = -1 if o.get("side") == "short" else 1
                    target, how = self._tight_level(o, price, k, now)
                    ib = self._move_ibkr(o, target, price, k, now, lambda: gw or self.a._gateway())
                    gw = ib.get("gw") or gw
                    said.append(f"{o.get('filled'):g}: {how}: {ib['said']}")
            finally:
                self.a._set("ibkr", st_ib)
        return {"why": "הסטופים הודקו: " + "; ".join(said)}

    def _run_tp(self, sig_id, sig, now):
        try:
            done = self._set_tp(sig, now)
        except Exception as e:
            done = {"status": "error", "why": f"{type(e).__name__}: {e}"[:300]}
        with self.lock:
            st = self._state()
            sig.update(status=done.pop("status", "done"), why=done.pop("why", None), result=done, done=now)
            st["signals"][sig_id] = sig
            self._save(st)
        self.a.note("mentor", f"{'✅' if sig['status'] == 'done' else '⏭️'} המנטור · {sig.get('symbol')}",
                    f"{sig['what']}" + (f" · {sig['why']}" if sig.get("why") else ""), now=now)
        return sig

    def _set_tp(self, sig, now):
        """(1.527) His target moved ("יש לעדכן יעד ל 3900") or off ("ביטול היעד"): our lots' target legs at IBKR moved to it
        (mapped to the fund as the entry's were) or cancelled. A target already past the price is not moved (said)."""
        mode = self.a.settings().get("ibkr_mode", "paper")
        with self.a.ib_lock:
            st_ib = self.a._get("ibkr", {"orders": {}})
            recs = self._held_now(st_ib, sig["symbol"], mode, sig)
            if not recs:
                return {"status": "skipped", "why": f"אין לנו עסקאות שלו ב-{sig['symbol']}"}
            q = self.a.quotes.get(sig["symbol"])
            price = q["price"] if q and now - q.get("ts", 0) <= 120 else None
            said = []
            try:
                gw = self.a._gateway()
                for o in recs:
                    k = -1 if o.get("side") == "short" else 1
                    tid = (o.get("ids") or {}).get("target")
                    if sig.get("tp_off"):
                        if tid:
                            gw.cancel(tid)
                            o["ids"]["target"], o["target"] = None, None
                        said.append(f"{o.get('filled'):g}: היעד בוטל" if tid else f"{o.get('filled'):g}: אין יעד")
                        continue
                    lvl, px = sig.get("tp_to"), o.get("proxy") or {}
                    level = ((o["entry"] * math.exp((px.get("beta") or 1.0) * math.log(lvl / under0(px)))
                              if px.get("under") and o.get("entry") else None) if px else lvl)
                    if not (level and price and tid) or (level - price) * k <= 0:
                        said.append(f"{o.get('filled'):g}: " + ("אין רגל יעד באינטראקטיב" if not tid else
                                                                  "היעד כבר מעבר למחיר / אין מחיר: לא הוזז"))
                        continue
                    gw.modify(tid, lmtPrice=_tick(level))
                    o["target"] = _tick(level)
                    if px:
                        px["tp"] = lvl
                    said.append(f"{o.get('filled'):g}: יעד {_tick(level):,.2f}")
            finally:
                self.a._set("ibkr", st_ib)
        return {"status": "done", "why": "; ".join(said)}

    def earnings_soon(self, sym, now):
        """(1.527) Earnings within 2 trading sessions: True / False, None when unknown. The repo keeps no earnings
        calendar yet (no Finnhub in the code): None, said on the short's record."""
        return None

    def _short_ok(self, gw, st_ib, sym, qty, mode, now):
        """(1.527, the owner: "stock shorts enter too") A short on a regular stock: never beside another book's order in
        it (Atlas', the owner's: one account nets them), never within 2 sessions before its earnings, and only when IBKR
        lends it (generic tick 236: above 2.5 easy; 1.5-2.5 when it has 3x our shares to lend). (why not, note)."""
        other = [o for o in st_ib["orders"].values() if o.get("symbol") == sym and o.get("strategy") != "mentor"
                 and o.get("mode", "paper") == mode and o["status"] in ("sent", "open")]
        if other:
            return "יש הוראה / פוזיציה של ספר אחר (אטלס / ידני) במניה: שורט של המנטור לא נכנס לידה", None
        e = self.earnings_soon(sym, now)
        if e:
            return "דוחות בתוך 2 ימי מסחר: לא נכנסים לשורט", None
        note = "אין נתוני דוחות במערכת: לא נבדק" if e is None else None
        fn = getattr(gw, "shortable", None)
        try:
            sh = fn(sym) if fn else None
        except Exception as e_:
            sh, note = None, f"{note or ''} · shortable: {type(e_).__name__}"
        if not sh or sh.get("tick") is None:
            return "אינטראקטיב לא אמר אם אפשר לשרט אותה: לא נכנסים", note
        t, shares = float(sh["tick"]), sh.get("shares")
        if t > 2.5:
            return None, note
        if t >= 1.5 and shares and shares >= 3 * qty:
            return None, note
        return f"אין מניות להשאלה באינטראקטיב (shortable {t:g}{f', {shares:g} מניות' if shares else ''}): לא נכנסים", note

    def _supersede(self, st, sig, now):
        """His correction (1.496): an entry of his without a symbol, still waiting, from the last CONTEXT seconds, with
        the same numbers as this one (every number either gives, the same): marked superseded by it, so the owner never
        approves both."""
        for s in st["signals"].values():
            if not (s.get("no_symbol") and s["status"] in ("waiting", "unclear") and 0 <= now - s["ts"] <= self.CONTEXT and s["id"] != sig["id"]):
                continue
            mine = {k: s.get(k) for k in self.NUMBERS if s.get(k) is not None}
            if mine and all(sig.get(k) is not None and abs(sig[k] - v) < 1e-9 for k, v in mine.items()):
                at = dt.datetime.fromtimestamp(now, a_ny()).strftime("%H:%M")
                s.update(status="superseded", why=f"תוקן בהודעה הבאה שלו: {sig['symbol']} ({at} ניו יורק)", superseded_by=sig["id"])

    @staticmethod
    def clear_move(p, text=""):
        """(1.522) His stop moved, clear enough to do by itself: to his entry, or by points with their side said; never
        a question, a "not", one for whoever wants it, or one whose asset is only assumed from his last message."""
        mv = p.get("move") or {}
        return (bool(mv) and (not mv.get("pts") or mv.get("dir") in ("above", "below")) and not p.get("assumed")
                and not MOVE_NOT.search(text or ""))

    def _run_move(self, sig_id, sig, signals, choice, now):
        try:
            done = self._move_stops(signals, sig, choice, now)
        except Exception as e:
            done = {"status": "error", "why": f"{type(e).__name__}: {e}"[:300]}
        with self.lock:
            st = self._state()
            sig.update(status=done.pop("status", "done"), why=done.pop("why", None), result=done, done=now)
            st["signals"][sig_id] = sig
            self._save(st)
        if sig["status"] == "unclear":
            self._unclear_later(sig, now)
        self.a.note("mentor", f"{'✅' if sig['status'] == 'done' else '❓' if sig['status'] == 'unclear' else '⏭️'} המנטור · "
                    f"{sig.get('symbol')}", f"{sig['what']}" + (f" · {sig['why']}" if sig.get("why") else ""), now=now)
        return sig

    def _move_stops(self, signals, sig, choice, now):
        """His stop moved (1.512): for each of his lots it names that we hold at IBKR, the level (his price, or from his
        entry (his trigger's level, else the underlying's price at his message; else ours at our entry) by his points),
        mapped to the fund as the entry's stop was (the fund's price and the underlying's then, the beta), kept on the
        record ("his_stop"); the watchdog (guard) takes the trade out when the price passes it. (1.522, the owner: IBKR's
        trailing stop moves there too, still trailing, only ever closer.) (1.527: by itself always: his points with no side
        said are on the loss side (his "STOPים לכניסה" after it is a tightening); his named lots ("2 ראשונות", the last)
        by his messages, ours of them only; a level already past the price never exits. The chaos review: a level past the
        price, or nearer / further than HIS_PCT, makes the message not understood: the trailing stop tightened instead
        (_tight_level, never 0.5% from the price); his stop is never moved further from the price than it was.)"""
        mv = sig.get("move") or {}
        S = self.a.settings()
        mode = S.get("ibkr_mode", "paper")
        with self.a.ib_lock:
            st_ib = self.a._get("ibkr", {"orders": {}})
            q = self.a.quotes.get(sig["symbol"])
            price = q["price"] if q and now - q.get("ts", 0) <= 120 else None
            side = (sig.get("scope") or {}).get("side") or (sig.get("side") if sig.get("side_said") else None)
            recs = sorted([o for o in self._orders(st_ib, sig["symbol"], mode) if o["status"] == "open" and (o.get("filled") or 0) > 0
                           and (not side or (o.get("side") or "long") == side)], key=lambda o: o.get("sent") or 0)
            which = mv.get("which")
            sc = sig.get("scope") or {}
            if (which == "last" or isinstance(which, (list, tuple)) or (sc.get("which") or "all") != "all"
                    or any(sc.get(f) for f in ("via_trigger", "yesterday", "before_week", "adds"))):
                # (1.532: his lots it names, as an exit's: the trigger's, the add, yesterday's, his last N...)
                named, why = self._named_lots(signals, sig, sig["ts"])
                if why:
                    return {"status": "unclear", "why": why}
                ids = {x["id"] for x in named}
                recs = [o for o in recs if o.get("signal") in ids]
            if not recs:
                return {"status": "skipped", "why": f"אין לנו עסקאות פתוחות שלו ב-{sig['symbol']} שהוא מתכוון אליהן"}
            if not price:
                return {"status": "skipped", "why": "אין מחיר עכשיו: הסטופ לא הוזז (השומר לא קיבל רמה חדשה)"}
            plan = []
            for o in recs:
                k = -1 if o.get("side") == "short" else 1
                px = o.get("proxy") or {}
                his = signals.get(o.get("signal")) or {}
                if mv.get("level"):
                    level_u = float(mv["level"])
                else:
                    # (his entry: his trigger's level when it waited for one, else the price at his message; ours when neither)
                    trig = (his.get("trigger") or {}).get("price")
                    base_u = ((trig or under0(his.get("ref"), px.get("symbol")) or under0(px)) if px
                              else (trig or o.get("entry") or o.get("ref")))
                    if not base_u:
                        continue
                    pts = float(mv.get("pts") or 0)
                    d = mv.get("dir")
                    sgn = (1 if d == "above" else -1 if d == "below" else k if d == "profit" else -k if d == "loss"
                           else k if choice == "toward" else -k if choice == "away" else -k if pts else 0)
                    level_u = base_u + sgn * pts
                if level_u <= 0:
                    continue
                level = ((o["entry"] * math.exp((px.get("beta") or 1.0) * math.log(level_u / under0(px)))
                          if px.get("under") and o.get("entry") else None) if px else level_u)
                plan.append((o, k, px, level_u, level))
            moved, gw, odd, kept = [], None, [], []
            try:
                for o, k, px, level_u, level in plan:
                    dist = (price - level) * k / price * 100 if level else None
                    if dist is None or not self.HIS_PCT[0] <= dist <= self.HIS_PCT[1]:
                        # (past the price now (a misread, oil's cents, a level of his already gone), or nearer / further
                        #  than HIS_PCT: not understood; never an exit: the trailing stop tightened (_tight_level), only closer)
                        # (1.528, the owner: nothing he didn't say: the stop stays where it is, only the urgent mail)
                        where = ("כבר מעבר למחיר" if dist is None or dist < 0.1 else
                                 f"{dist:.2f}% מהמחיר, מחוץ לטווח {self.HIS_PCT[0]:g}-{self.HIS_PCT[1]:g}%")
                        odd.append(f"{o.get('filled'):g}: הרמה שלו ({level_u:,.2f}) {where}: הסטופ לא הוזז")
                        continue
                    old, old_u = o.get("his_stop"), (px.get("stop") if px else None)
                    if (old and (level - old) * k < -1e-9) or (old_u and (level_u - old_u) * k < -1e-9):
                        # (the chaos review: his stop only ever closer: one further than his last is kept where it was)
                        kept.append(f"{o.get('filled'):g}: הרמה ({level_u:,.2f}) רחוקה יותר מהסטופ שלו "
                                    f"({old_u if old_u else old:,.2f}): נשאר")
                        continue
                    if px:  # (his level is the underlying's: kept in it; in the fund's price only when it can be mapped)
                        px["stop"] = round(level_u, 2)
                    o.update(his_stop=_tick(level), his_moved=now, his_moved_by=sig["id"])
                    ib = self._move_ibkr(o, _tick(level), price, k, now, lambda: gw or self.a._gateway())
                    gw = ib.get("gw") or gw
                    moved.append(f"{o.get('filled'):g} ב-{_tick(level):,.2f}" + (f" ({level_u:,.2f})" if px else "") + f" ({ib['said']})")
            finally:
                self.a._set("ibkr", st_ib)
        if odd:
            return {"status": "unclear", "why": "רמת סטופ לא סבירה, לא הובן (לא נעשה כלום, נשלח מייל): " + "; ".join(odd + moved + kept),
                    "moved": len(moved), "unclear_lots": len(odd)}
        if not moved:
            return {"status": "skipped", "why": "; ".join(kept) or "אין מחיר כניסה שלו לחשב ממנו את הסטופ"}
        return {"status": "done", "why": "הסטופ שלו הוזז: " + "; ".join(moved + kept), "moved": len(moved)}

    def _move_ibkr(self, o, level, price, k, now, gateway):
        """(1.522) IBKR's trailing stop of a trade to his new level, only when it is closer than where IBKR's may be now
        (the record's stop isn't IBKR's live one: ib_async doesn't refresh a trail's stop; where it may be is worked out
        from the best price seen since the entry, at its percent), and on the right side of the price now. (1.527, the chaos
        review: its trailing amount set too, never only trailStopPrice: the new distance, never under floor_pct nor over
        the percent it had.)"""
        stop_id = (o.get("ids") or {}).get("stop")
        if not (level and stop_id):
            return {"said": "באינטראקטיב: אין סטופ להזיז"}
        if not price:
            return {"said": "באינטראקטיב: אין מחיר עכשיו, השומר שומר על הרמה"}
        if (price - level) * k <= price * 0.001:
            return {"said": "המחיר כבר עבר אותה: השומר יוצא"}
        tp, may = self._trail_may(o, price, k)
        if (level - may) * k <= price * 0.001:
            return {"said": f"הנגרר כבר ב-{may:,.2f} בערך: נשאר"}
        dist = (price - level) * k / price * 100
        tp_new = round(min(tp, max(self.floor_pct(o["symbol"], price, None, now), dist)), 2)
        try:
            gw = gateway()
            mod = getattr(gw, "modify_checked", None) or gw.modify
            ok = mod(stop_id, trailingPercent=tp_new, trailStopPrice=level)
        except Exception as e:
            self.a.ibkr_alert("הזזת הסטופ של המנטור", f"{type(e).__name__}: {e}", o["symbol"], now)
            return {"said": f"אינטראקטיב: {type(e).__name__}"}
        if not ok:
            return {"gw": gw, "said": "אינטראקטיב לא אישר: השומר שומר על הרמה"}
        o.update(stop=level, stop_moved=now, trail_pct=tp_new)
        return {"gw": gw, "said": f"נגרר מ-{level:,.2f}, {tp_new:g}%"}

    def _ref_now(self, sig, now):
        """The prices known in memory now (no I/O): the underlying's (a stock's own) and the ETF's / the stock's."""
        q = self.a.quotes.get(sig["symbol"])
        etf = q["price"] if q and now - q.get("ts", 0) <= 300 else None
        if sig.get("asset") == "proxy":
            u = self.uq.get(sig.get("under_symbol"))
            under = self._under_live(sig.get("under_symbol"), now) or (  # (1.512: the live fund's, the second's)
                his_px(sig.get("under_symbol"), u["price"]) if u and now - u["read"] <= 120 and now - u["ts"] <= self.UNDER_STALE else None)
        else:
            under = etf
        return {"under": under, "etf": etf, "ts": now, "basis": "his"}  # (1.527: on his basis, his_px)

    def decide(self, sig_id, yes, size=None, now=None, choice=None):
        """The owner on a signal that waits: do it (at the size he picks, for one that wasn't clear) or not. choice (1.512,
        the mail's buttons): an unclear entry's side ("long" / "short": never a default), his stop moved's reading
        ("toward" / "away" the profit, when he said no side of his entry)."""
        now = now or time.time()
        if choice in ("long", "short", "toward", "away"):
            yes = True
        with self.lock:
            st = self._state()
            sig = st["signals"].get(sig_id)
            if not sig or sig["status"] not in ("waiting", "armed", "queued", "unsupported", "off"):
                raise ValueError("האיתות הזה כבר לא ממתין")
            if self._off(sig):
                raise ValueError(OFF_WHY)
            # (the chaos review: a side or a reading only for the one it was asked of, waiting: the mail's other button,
            #  pressed after, never says "short" of a long already armed)
            if (choice in ("long", "short") and (sig["kind"] != "unclear" or sig["status"] != "waiting")) or \
                    (choice in ("toward", "away") and sig["kind"] != "stop"):
                raise ValueError(f"כבר הוחלט על האיתות הזה ({sig['status']})")
            if not yes:
                sig.update(status="declined", why="ויתרת", decided=now)
                self._save(st)
                return sig
            if sig["kind"] == "stop":
                if sig["status"] != "waiting":
                    raise ValueError("האיתות הזה כבר לא ממתין")
                mv = sig.get("move") or {}
                if mv.get("pts") and not mv.get("dir") and choice not in ("toward", "away"):
                    raise ValueError("לבחור לאיזה כיוון: לכיוון הרווח או לכיוון ההפסד מהכניסה")
                sig.update(status="running", started=now, decided=now, owner_ok=True, choice=choice)
                self._save(st)
                signals = dict(st["signals"])
            else:
                if sig["status"] == "unsupported":
                    raise ValueError("עוד אי אפשר לבצע את זה אוטומטית (חוזים / שורט במניות)")
                if sig.get("no_symbol"):
                    raise ValueError(f"{NO_SYMBOL} (אפשר רק לדלג)")
                if sig["status"] == "queued":
                    raise ValueError("האיתות כבר בתור: יישלח לבד כשהפרה-מרקט נפתח")
                if sig["kind"] == "unclear":
                    # (1.512: its side is the owner's to say, never a default long: "יש לעדכן סטופ", approved, was a long)
                    if choice not in ("long", "short") or sig.get("symbols"):
                        raise ValueError("לא ברור מה לעשות: לבחור לונג או שורט (או לדלג)")
                    if choice == "short" and sig.get("asset") != "proxy":
                        # (1.522, the chaos review: a stock's short by this button had no borrow, SSR or price check; a
                        #  short is the funds' only, till the owner says otherwise)
                        raise ValueError("שורט על מניה רגילה עוד לא נתמך: רק דרך קרן (זהב, נאסד\"ק, S&P וכו')")
                    sig.update(kind="enter", side=choice, side_said=True, size=float(size or sig.get("size") or 1.0))
                    sig["what"] = describe(sig)
                elif sig["kind"] == "cancel":  # (1.510: his cancel after we were in: the owner's yes closes it)
                    sig.update(kind="exit", from_cancel=True)
                    sig["what"] = describe(sig)
                state = "armed" if sig.get("trigger") else "queued" if self.session(now) == "closed" else "go"
                sig.update(status=state, why=self.QUEUED if state == "queued" else None, decided=now, owner_ok=True)
                self._save(st)
        if sig["kind"] == "stop":  # (outside the mentor's lock: the IBKR lock is taken there)
            return self._run_move(sig_id, sig, signals, choice, now)
        if sig["status"] == "go":
            return self.execute(sig_id, now)
        return sig

    # ---------- the account ----------
    def _orders(self, st_ib, sym, mode):
        """The mentor's records in a stock, in or on their way in; one whose exit is out isn't (it comes back when the
        exit is cancelled unfilled: follow_exit)."""
        return [o for o in st_ib["orders"].values() if o.get("strategy") == "mentor" and o["symbol"] == sym
                and o.get("mode", "paper") == mode and o["status"] in ("sent", "open") and not o.get("exit_sent")
                and not (o["status"] == "sent" and o.get("cancel_sent"))]

    def units(self, sym, st_ib=None, mode=None):
        st_ib = st_ib or self.a._get("ibkr", {"orders": {}})
        mode = mode or self.a.settings().get("ibkr_mode", "paper")
        return sum(o.get("units") or 0 for o in self._orders(st_ib, sym, mode))

    def _quote(self, gw, sym, now, sess="open"):
        """The ETF's / the stock's quote now ({"price", and IBKR's "bid" / "ask" / "last" when it has them}): IBKR's,
        else the last one kept (5 minutes); outside the session, Yahoo's read ahead (prefetch: never Yahoo here, under
        the IBKR lock). NoPrice when none."""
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
        y = self.yq.get(sym)
        if sess != "open" and y and now - y["ts"] <= 300:
            return {"price": y["price"], "ts": y["ts"], "source": "yahoo"}
        raise NoPrice(f"אין מחיר עדכני ל-{sym}")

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
    def _under_live(self, ysym, now):
        """(1.512) An underlying's price now from its live fund (UNDER_LIVE: GLD for gold, QQQ for NASDAQ): IBKR's price of
        the fund (30 seconds at most) times the ratio measured at one moment; None when either is missing."""
        tr, r = UNDER_LIVE.get(ysym), self.ratio.get(ysym)
        q = tr and self.a.quotes.get(tr)
        if not (r and q and q.get("price") and now - q.get("ts", 0) <= 30 and now - r["ts"] <= 6 * 3600):
            return None
        live = q["price"] * r["r"]
        y = self.uq.get(ysym)  # (the chaos review: a ratio gone wrong, a roll, never trusted 3% from Yahoo's own fresh price)
        if y and now - y["read"] <= 120 and now - y["ts"] <= self.UNDER_STALE and abs(live / y["price"] - 1) > 0.03:
            return None
        return his_px(ysym, live)

    def measure_ratio(self, ysym, now):
        """The underlying's price over its live fund's at the same minute (Yahoo's futures price, with its own time, and
        the fund's minute bar of that time): kept RATIO_EVERY seconds."""
        tr = UNDER_LIVE.get(ysym)
        r = self.ratio.get(ysym)
        if not tr or (r and now - r["ts"] < self.RATIO_EVERY) or now - self.ratio_try.get(ysym, 0) < 120:
            return r
        self.ratio_try[ysym] = now  # (the chaos review: a failed read tried again in 2 minutes, not every 5 seconds)
        x = self.fetch(ysym)
        f = self.fetch_at(tr, x["ts"])
        if f and f > 0 and abs(now - x["ts"]) <= 3600:
            self.ratio[ysym] = {"r": x["price"] / f, "ts": now, "at": x["ts"]}
            if ysym in CARRY:
                try:
                    self.carry_watch(ysym, x["price"] / f, now)
                except Exception as e:
                    log.warning("Mentor: carry watch: %s", e)
        return self.ratio.get(ysym)

    def carry_watch(self, ysym, r, now):
        """(1.527, the chaos review) The carry measured: the future over its live fund (GC=F / GLD; the fund follows spot,
        its fee ~0.03% a month), its first measure since CARRY was fitted kept as the base. Off it by more than
        CARRY_DRIFT (Yahoo's GC=F rolled to the next contract, or the carry itself moved): said on the page once a New
        York day, CARRY to be fitted again. The drift (or None at the first measure)."""
        W = self.a._get("mentor_carry", {}) or {}
        w = W.get(ysym)
        if not w or w.get("carry") != CARRY[ysym]:
            W[ysym] = {"base": r, "ts": now, "carry": CARRY[ysym]}
            self.a._set("mentor_carry", W)
            return None
        drift = r / w["base"] - 1
        w.update(last=round(r, 6), last_ts=now, drift=round(drift, 5))
        day = dt.datetime.fromtimestamp(now, a_ny()).date().isoformat()
        if abs(drift) > CARRY_DRIFT and w.get("said") != day:
            w["said"] = day
            since = dt.datetime.fromtimestamp(w["ts"], a_ny()).strftime("%d.%m")
            self.a.note("mentor", "⚠️ המנטור · הפער של הזהב", f"{ysym} מול הקרן שלו זז {drift:+.2%} מאז {since}: כנראה יאהו "
                        f"עבר לחוזה הבא (או שהפער השתנה). המחירים שלו בזהב (CARRY {CARRY[ysym]:.2%}) כבר לא מדויקים: לכייל מחדש",
                        "bad", now=now)
        self.a._set("mentor_carry", W)
        return drift

    def under_now(self, ysym, now, fetch=True):
        """An underlying's price now: from its live fund when there is one (1.512), else poll()'s last read when fresh,
        else read now (fetch); NoPrice when there's none fresh (or it may not be read here: under the IBKR lock)."""
        live = self._under_live(ysym, now)
        if live:
            return live
        q = self.uq.get(ysym)
        if not (q and now - q["read"] <= 60):
            if not fetch:
                raise NoPrice(f"אין מחיר עדכני ל-{ysym}")
            try:
                x = self.fetch(ysym)
            except Exception as e:
                raise NoPrice(f"אין מחיר ל-{ysym}: {e}"[:200])
            q = self.uq[ysym] = {"price": x["price"], "ts": x["ts"], "read": now}
        if now - q["ts"] > self.UNDER_STALE:
            raise NoPrice(f"אין מחיר עדכני ל-{ysym} (האחרון לפני {int((now - q['ts']) // 60)} דקות)")
        return his_px(ysym, q["price"])

    def beta(self, etf, now, fetch=True):
        """The ETF's beta to its underlying: the slope of their daily log returns over BETA_DAYS trading days, measured
        once a New York day (kept within BETA_BOUNDS); the fund's own multiple when it can't be measured (tried again
        within the hour). {"beta", "raw", "n", "day", "source": "ols" / "fallback"}. fetch False: what is kept, never
        read now (under the IBKR lock)."""
        B = self.a._get("mentor_beta", {}) or {}
        b = B.get(etf)
        day = dt.datetime.fromtimestamp(now, a_ny()).date().isoformat()
        under, fallback = proxy_of(etf)
        if not fetch:
            return b or {"beta": fallback, "raw": None, "n": 0, "day": day, "ts": now, "source": "fallback"}
        if b and b.get("day") == day and (b.get("source") == "ols" or now - b.get("ts", 0) < 3600):
            return b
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

    def prefetch(self, sig, now, sess):
        """What a signal will need from Yahoo, read before the IBKR lock is taken (1.496): a proxy's underlying and beta,
        and outside the session the ETF's / the stock's price as a last resort. A failure here only leaves it unread."""
        if sig.get("asset") == "proxy":
            try:
                self.measure_ratio(sig["under_symbol"], now)
            except Exception as e:
                log.warning("Mentor: the ratio of %s: %s", sig.get("under_symbol"), e)
            try:
                self.under_now(sig["under_symbol"], now)
            except Exception as e:
                log.warning("Mentor: %s: %s", sig.get("under_symbol"), e)
            try:
                self.beta(sig["symbol"], now)
            except Exception as e:
                log.warning("Mentor: the beta of %s: %s", sig.get("symbol"), e)
        if sess != "open":
            q = self.a.quotes.get(sig["symbol"])
            if not (q and now - q.get("ts", 0) <= 60):
                try:
                    x = self.fetch(sig["symbol"])
                    self.yq[sig["symbol"]] = {"price": x["price"], "ts": x["ts"]}
                except Exception as e:
                    log.warning("Mentor: Yahoo %s: %s", sig.get("symbol"), e)

    def levels(self, sig, price, now):
        """His levels for the trade at `price` (the ETF's / the stock's now): his target and his stop (from his points
        too: from the underlying's price now), mapped to the ETF for a proxy. {"tp", "his_stop", "under", "beta",
        "tp_under", "his_under"}, or {"skip": why} when his stop is already past the price. Never reads Yahoo: what
        prefetch() read (NoPrice when a level needs an underlying's price there isn't)."""
        k = -1 if sig.get("side") == "short" else 1
        proxy = sig.get("asset") == "proxy"
        if proxy and not any(sig.get(x) for x in ("stop", "stop_pts", "stop_pct", "tp", "tp_pts")):
            try:  # (no level of his to map: the underlying's price only kept, never a reason not to enter)
                u = self.under_now(sig["under_symbol"], now, fetch=False)
            except NoPrice:
                u = None
            return {"tp": None, "his_stop": None, "under": u, "beta": None, "beta_source": None, "tp_under": None, "his_under": None}
        if proxy:
            u = self.under_now(sig["under_symbol"], now, fetch=False)
            b = self.beta(sig["symbol"], now, fetch=False)
            m = lambda lvl: price * math.exp(b["beta"] * math.log(lvl / u))
        else:
            u, b, m = price, None, (lambda lvl: lvl)
        his = sig.get("stop") or (u - k * sig["stop_pts"] if sig.get("stop_pts") else
                                  u * (1 - k * sig["stop_pct"] / 100) if sig.get("stop_pct") else None)
        tp_u = sig.get("tp") or (u + k * sig["tp_pts"] if sig.get("tp_pts") else None)
        if his is not None and (his - u) * k >= 0:
            return {"skip": f"הסטופ שלו ({his:,.2f}) כבר {'מתחת ל' if k < 0 else 'מעל ל'}מחיר עכשיו ({u:,.2f}): לא נכנסים"}
        tp = round(m(tp_u), 2) if tp_u and tp_u > 0 else None
        if tp and (tp - price) * k <= 0:
            tp = None
        return {"tp": tp, "his_stop": round(m(his), 2) if his and his > 0 else None, "under": u if proxy else None,
                "beta": b and b["beta"], "beta_source": b and b["source"], "tp_under": tp_u, "his_under": his}

    def execute(self, sig_id, now=None):
        """Do a signal now (its price, if it had one, was reached): the record says what was done and why. A queued or
        armed one that can't go for a reason that passes (no gateway, no fresh price) is tried again a minute later,
        for RETRY_FOR seconds."""
        now = now or time.time()
        with self.lock:
            st = self._state()
            sig = st["signals"].get(sig_id)
            if not sig or sig["status"] not in ("go", "armed", "queued"):
                return sig
            if self._off(sig):  # (1.590: gold is off)
                sig.update(status="ignored", why=OFF_WHY, done=now)
                self._save(st)
                return sig
            was = sig["status"]
            S = self.a.settings()
            # (1.527: his exit at his price: his lots named when it is reached, not before; the chaos review: the lots open at
            #  his message, never one opened after it)
            if sig["kind"] in ("exit", "reduce") and "lots" not in sig and self._pick(st, sig, sig["ts"]):
                self._save(st)
                if sig["status"] == "unclear":
                    self._unclear_later(sig, now)  # (1.532: his lots it names not read exactly: mailed at once, nothing done)
                return sig
            # (1.510, the chaos review: the queue and the armed honour the settings as they are now: off sends nothing,
            #  "באישור שלי" makes one the owner didn't approve wait for him. A cancel only ever takes off: it goes)
            if was in ("queued", "armed") and sig["kind"] != "cancel":
                if not S.get("mentor_on", True):
                    sig.update(status="off", why="המסחר לפי המנטור כבוי בהגדרות", done=now)
                    self._save(st)
                    return sig
                if not S.get("mentor_auto", True) and not sig.get("decided") and sig["kind"] in ("enter", "flip"):
                    sig.update(status="waiting", why="מצב 'באישור שלי': ממתין לאישור שלך", wait_from=now)
                    self._save(st)
                    return sig
            sig.update(status="running", started=now)
            self._save(st)
        t0 = time.time()
        try:
            done = self._do(sig, now, was)
            if isinstance(done, dict):  # (1.512: how long each step took, in milliseconds: the page and the review see it)
                t_lock = done.pop("t_lock", None)
                done["ms"] = {"total": round((time.time() - t0) * 1000),
                              **({"to_lock": round((t_lock - t0) * 1000)} if t_lock else {})}
            sig.update(status=done.pop("status", "done"), why=done.pop("why", None), result=done, done=now)
            if sig["status"] == "waiting":
                sig["wait_from"] = now
            if sig["status"] == "queued":  # (the session ended while it was tried again: queued for the next one, not an error)
                sig.pop("go_retry", None)
        except Retry as e:
            first = sig.get("retry_from") or now
            if was in ("queued", "armed") and now - first < self.RETRY_FOR:
                sig.update(status=was, why=f"ינסה שוב בעוד דקה: {e}"[:300], retry_from=first,
                           retry_at=now + (15 if sig.get("go_retry") else 60))
            elif was == "go" and now - first < self.GO_RETRY:
                # (1.512: one to go now with no price yet, or no gateway a moment: tried again in 15 seconds, for
                #  GO_RETRY seconds; was an error at once)
                sig.update(status="queued", why=f"ינסה שוב בעוד רגע: {e}"[:300], retry_from=first, retry_at=now + 15,
                           go_retry=True)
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
        if (was in ("queued", "armed") and sig["status"] == was) or sig.get("go_retry") and sig["status"] == "queued":
            return sig  # (tried again in a minute: not said every minute)
        if sig["status"] == "waiting":
            self.ask(sig, now)  # (1.512: the mail with the buttons)
        icon = {"done": "✅", "skipped": "⏭️", "error": "⚠️", "queued": "🕓", "waiting": "✋"}.get(sig["status"], "•")
        self.a.note("mentor", f"{icon} המנטור · {sig.get('symbol')}", f"{sig['what']}" + (f" · {sig['why']}" if sig.get("why") else ""),
                    "bad" if sig["status"] == "error" else "info", now=now)
        return sig

    def _do(self, sig, now, was="go"):
        a = self.a
        S = a.settings()
        mode = S.get("ibkr_mode", "paper")
        if sig.get("asset") == "proxy" and sig.get("underlying") in PROXIES:
            # (1.579: the fund found again now, not at his message: gold in GLD only while a lot of his is still in it,
            #  this signal itself left out, so GLD and GDX are never both held and his exit finds what is held)
            sig["symbol"] = self.etf_of(sig["underlying"], None, mode, exclude=sig.get("id"))
        sym = sig["symbol"]
        sess = self.session(now)
        if sig["kind"] == "cancel":  # (1.510: a cancel at IBKR goes at any hour)
            return self._cancel_sent(sig, mode, now)
        if sess == "closed":  # (the night, the weekend, a holiday: it goes when the pre-market opens)
            return {"status": "queued", "why": self.QUEUED}
        self.prefetch(sig, now, sess)  # (Yahoo, before the IBKR lock)
        with a.ib_lock:
            t_lock = time.time()
            try:
                gw = a._gateway()
            except ValueError as e:
                raise NoGateway(str(e))
            st_ib = a._get("ibkr", {"orders": {}})
            try:
                mine = self._orders(st_ib, sym, mode)
                have = sum(o.get("units") or 0 for o in mine)
                if sig["kind"] == "flip":
                    # (1.527: his flip: his lots of the other side out first; then, unless his words were an exit's
                    #  ("יוצאים מהשורט ועוברים ללונג": live, only the exit), his new lot when the exit has filled)
                    opp = [o for o in mine if (o.get("side") or "long") != sig["side"]]
                    if opp:
                        out = self._sell(gw, st_ib, opp, 1.0, now, {**sig, "kind": "exit"}, sess)
                        if sig.get("close_only"):
                            return {**out, "status": "done", "why": "היציאה מהצד השני נשלחה (ההודעה במילים של יציאה: לא נכנסים לבד)"}
                        sig["flip_out"] = now
                        raise NoPrice("היציאה מהצד השני נשלחה: הכניסה ההפוכה כשתתמלא")
                    if sig.get("close_only"):
                        return {"status": "skipped", "why": "אין לנו את הצד השני: לא נכנסים (ההודעה במילים של יציאה)"}
                    mine = [o for o in mine if (o.get("side") or "long") == sig["side"]]
                    out = self._enter(gw, st_ib, sig, mine, sum(o.get("units") or 0 for o in mine), mode, now, sess, was)
                elif sig["kind"] == "enter":
                    out = self._enter(gw, st_ib, sig, mine, have, mode, now, sess, was)
                else:
                    sc = sig.get("scope") or {}
                    mine = self._side(mine, {"side_said": bool(sc.get("side") or sig.get("side_said")),
                                             "side": sc.get("side") or sig.get("side")})
                    # (1.527, the chaos review: never a lot of ours that went in after his message: his exit is not about it)
                    born = {x["id"]: x["ts"] for x in self._state()["signals"].values()}
                    mine = [o for o in mine if born.get(o.get("signal"), o.get("sent") or 0) <= sig["ts"] + 1e-6]
                    if "lots" in sig and not sig.get("plain"):
                        # (1.527: his named lots only, ours of them: never one he keeps)
                        mine = [o for o in mine if o.get("signal") in set(sig["lots"])]
                    elif sig.get("lot"):  # (before 1.527: his last trade only: its own record)
                        mine = [o for o in mine if o.get("signal") == sig["lot"]]
                    elif sig.get("first"):  # (1.512: his first trade(s): our oldest lots in it)
                        lots = sorted({o.get("signal") for o in mine}, key=lambda i: min(x.get("sent") or 0 for x in mine if x.get("signal") == i))
                        keep_ids = set(lots[:int(sig["first"])])
                        mine = [o for o in mine if o.get("signal") in keep_ids]
                    if sc.get("in_profit") or sc.get("losers"):
                        mine = self._by_profit(gw, mine, sym, now, sess, bool(sc.get("in_profit")))
                    have = sum(o.get("units") or 0 for o in mine)
                    if not mine:
                        return {"status": "skipped", "why": f"אין לנו עסקה של המנטור ב-{sym} מאלה שהוא מתכוון אליהן"}
                    if sig["kind"] == "reduce" and sig.get("part"):
                        # (1.527: "יש לצמצם חצי" is half of each of his lots, ours mapped to them; a half share rounds to selling)
                        out = self._sell(gw, st_ib, mine, sig["part"], now, sig, sess, per_lot=True)
                    else:
                        keep = (0.0 if sig["kind"] == "exit" else sig["size"] if sig.get("size") is not None else have / 2)
                        if keep >= have - 1e-9:
                            return {"status": "skipped", "why": "כבר בכמות הזאת או פחות"}
                        out = self._sell(gw, st_ib, mine, 1 - keep / have if have else 1.0, now, sig, sess)
            finally:  # (what was sent is recorded, even when a later step failed)
                a._set("ibkr", st_ib)
            if isinstance(out, dict):
                out["t_lock"] = t_lock
            a._read_account(gw, mode, now)
        return out

    def _cancel_sent(self, sig, mode, now):
        """His cancel at IBKR (1.510): our entries in the symbol (his side) not filled yet, cancelled there; the minute's
        look settles each (not filled: skipped; part of it filled: a position with its stop). One already in: waits for
        the owner's yes, never closed by itself."""
        a = self.a
        with a.ib_lock:
            try:
                gw = a._gateway()
            except ValueError as e:
                raise NoGateway(str(e))
            st_ib = a._get("ibkr", {"orders": {}})
            mine = self._side(self._orders(st_ib, sig["symbol"], mode), sig)
            n = 0
            try:
                for o in [x for x in mine if x["status"] == "sent"]:
                    gw.cancel(o["ids"]["parent"])
                    o.update(cancel_sent=now, cancel_why=f"בוטלה לפני שהתמלאה: ביטול של המנטור ({self._hm(now)} ניו יורק)")
                    n += 1
            finally:
                a._set("ibkr", st_ib)
        held = [o for o in mine if o["status"] == "open"]
        why = "; ".join(x for x in (f"בוטלו {sig['unsent']} איתותים שלו שעוד לא נשלחו" if sig.get("unsent") else "",
                                    f"בוטלו באינטראקטיב {n} כניסות שעוד לא התמלאו" if n else "") if x)
        if held:  # (1.527: a cancel never closes a lot already in, and nothing waits for the owner)
            return {"status": "done" if n or sig.get("unsent") else "skipped", "why": (why + ". " if why else "") + self._held_why(held),
                    "cancelled": n}
        return {"status": "done" if n or sig.get("unsent") else "skipped", "why": why or "אין מה לבטל", "cancelled": n}

    def _by_profit(self, gw, mine, sym, now, sess, profit):
        """(1.527) His lots in profit ("כל מה שברווח", "שבתוך הכסף") / at a loss: by his price (a proxy's underlying now
        against his level at the entry), else the fund's against our entry."""
        out = []
        try:
            price = self._quote(gw, sym, now, sess)["price"]
        except NoPrice:
            price = None
        for o in mine:
            k = -1 if o.get("side") == "short" else 1
            px = o.get("proxy") or {}
            try:
                u = self.under_now(px["symbol"], now, fetch=False) if px.get("symbol") and px.get("under") else None
            except NoPrice:
                u = None
            gain = ((u - under0(px)) * k if u else (price - o["entry"]) * k if price and o.get("entry") else None)
            if gain is None:
                continue  # (not known: never closed on a guess)
            if (gain > 0) == profit:
                out.append(o)
        return out

    def _enter(self, gw, st_ib, sig, mine, have, mode, now, sess, was="go"):
        from .ibkr import trail_offset
        a, S, sym = self.a, self.a.settings(), sig["symbol"]
        short = sig.get("side") == "short"
        k = -1 if short else 1
        if any((o.get("side") == "short") != short for o in mine):
            return {"status": "skipped", "why": f"יש לנו {'לונג' if short else 'שורט'} של המנטור ב-{sym}: קודם יוצאים ממנו"}
        rt = getattr(getattr(a, "radar", None), "trade", None)  # (1.570: the radar's trading mode's trade in the symbol,
        held_rt = rt.holds(sym) if rt is not None else None   # one account: its shares would be counted as ours)
        if held_rt:
            return {"status": "skipped", "why": held_rt}
        try:  # (the account's positions now, from IBKR, not the page's last reading: 1.496)
            held = gw.positions() or {}
        except Exception as e:
            raise NoGateway(f"קריאת הפוזיציות: {type(e).__name__}: {e}")
        pos = (held.get(sym) or (0.0,))[0]
        if pos * k < 0 and sig.get("kind") == "flip" and sig.get("flip_out"):
            raise NoPrice("ממתין שהיציאה מהצד השני תתמלא לפני הכניסה ההפוכה")
        if pos * k < 0:  # (a sale against a long held closes it, never opens a short; and a buy, a short's)
            return {"status": "skipped", "why": f"בחשבון יש {sym} בכיוון ההפוך ({pos:g} מניות): הוראה בכיוון הזה הייתה סוגרת אותה"}
        if sig.get("add") or sig.get("lot") is True or sig.get("kind") == "flip":
            # (1.510: "הוספה", "מוסיף", "מחזיר": a lot of its own beside the ones held, within the caps. 1.527: every
            #  template of his is a lot of its own too, never "already in"; past the caps: skipped, said, never waiting)
            add = min(self.MAX_UNITS, sig["size"] if sig.get("size") is not None else 1.0)
            if not sig.get("owner_ok") and len(mine) >= self.MAX_LOTS:
                return {"status": "skipped", "why": f"כבר {len(mine)} עסקאות פתוחות שלו ב-{sym} (עד {self.MAX_LOTS}): לא נכנסים לעוד אחת"}
        else:
            want = min(self.MAX_UNITS, sig["size"] if sig.get("size") is not None else 1.0)
            add = want - have
            if add <= 1e-9:
                return {"status": "skipped", "why": "כבר בפנים בכמות הזאת"}
        q = self._quote(gw, sym, now, sess)
        price = q["price"]
        lv = self.levels(sig, price, now)
        if lv.get("skip"):
            return {"status": "skipped", "why": lv["skip"]}
        # (a queued one sent at the pre-market, an armed one that fired: let go when the price ran more than MOVED from
        #  his message's (the queued) or his level (the armed); 1.496)
        if was in ("queued", "armed"):
            now_u = lv["under"] if sig.get("asset") == "proxy" else price
            T = sig.get("trigger")
            base = T["price"] if was == "armed" and T else under0(sig.get("ref"), sig.get("under_symbol"))
            if not (now_u and base):  # (never skipped silently: no price to check against waits the retry hour, then goes)
                if now - (sig.get("retry_from") or now) < self.RETRY_FOR:
                    raise NoPrice("אין עדיין מחיר מההודעה (או מעכשיו) לבדיקת התזוזה")
                return {"status": "skipped", "why": "אין מחיר מההודעה: אי אפשר לבדוק כמה המחיר זז מאז, לא נכנסים"}
            # (1.510, the chaos review: his target reached since, or a run in his favour of more than his own stop's
            #  distance (1R), and it's late; with no stop of his, MOVED either way as before)
            # (1.527: a target of his on the wrong side of his entry (07.12, "טריגר 3804 ... טייק פרופיט 3647") is no
            #  target: the entry goes without one, never "reached")
            if lv["tp_under"] and (lv["tp_under"] - base) * k > 0 and (lv["tp_under"] - now_u) * k <= 0:
                return {"status": "skipped", "why": f"המחיר כבר הגיע ליעד שלו ({lv['tp_under']:,.2f}) מאז ההודעה: לא נכנסים באיחור"}
            R = abs(base - lv["his_under"]) if lv["his_under"] else None
            if R and (now_u - base) * k > R:
                return {"status": "skipped", "why": f"המחיר רץ לטובתו יותר מהמרחק לסטופ שלו (1R = {R:,.2f}) מאז "
                        f"{'הרמה שלו' if was == 'armed' else 'ההודעה'} ({base:,.2f} → {now_u:,.2f}): לא נכנסים באיחור"}
            if not R and abs(now_u / base - 1) > self.MOVED:
                return {"status": "skipped", "why": f"המחיר זז {abs(now_u / base - 1):.1%} מאז {'הרמה שלו' if was == 'armed' else 'ההודעה'}"
                        f" ({base:,.2f} → {now_u:,.2f}): לא נכנסים באיחור"}
        # (1.520, the owner, 06.12.2026: "the stop where he says it, in points, a price or a percent, only trailing". The
        #  trailing stop starts at his stop (mapped to the ETF) and trails at his distance; with no stop of his, the
        #  setting's. The size stays at the larger of the two distances: never bigger than before for a tight stop of his)
        pct = base_pct = self.trail_pct()
        his = lv.get("his_stop")
        if his and (price - his) * k > 0:
            pct = round((price - his) * k / price * 100, 2)
            # (the chaos review: a distance inside the spread's room could put the stop past the fill: it waits)
            spread = (q["ask"] - q["bid"]) / price * 100 if q.get("ask") and q.get("bid") and q["ask"] > q["bid"] else 0.0
            lo = max(self.HIS_PCT[0], round(2 * spread, 2))
            if self.leveraged(sym):  # (1.527, the chaos review: a 2x / 3x fund's never inside its 30 minutes' range)
                lo = max(lo, self.floor_pct(sym, price, q, now))
            # (1.527: never waiting: a stop of his inside the spread's room starts at the room's edge; one further than
            #  HIS_PCT's top (a misread level) trails at the setting's percent, his own level kept for the watchdog)
            pct = base_pct if pct > self.HIS_PCT[1] else max(pct, lo)
        per = price * max(pct, base_pct) / 100  # (what a share may lose, for the size)
        # (1.522, the owner, 06.12.2026: "the trade's size is always $6,000": mentor_size a full one, his "חצי" half of it,
        #  his risk's percent no longer sizes it)
        size = float(S.get("mentor_size") or 6000.0)
        qty = int(size * add // price)
        cap = float(S.get("mentor_max_risk_pct") or 10.0)
        if mine and not sig.get("owner_ok") and qty >= 1:  # (his lots in it together, at the trailing stop's distance)
            worth = (a.status.get("ibkr_acct") or {}).get("net_liq") or 0
            held = sum((o.get("filled") or o.get("qty") or 0) * (o.get("entry") or o.get("ref") or price) * max(o.get("trail_pct") or base_pct, base_pct) / 100 for o in mine)
            if not worth or held + qty * per > worth * cap / 100 + 1e-6:
                return {"status": "skipped", "why": f"הוספה: הסיכון שלו ב-{sym} יחד (${held + qty * per:,.0f}) מעל {cap:g}% מהתיק: לא נכנסים"}
        if qty < 1:
            return {"status": "skipped", "why": f"פחות ממניה אחת: מניה עולה ${price:,.2f}, הסכום לטרייד ${size * add:,.0f}"}
        short_note = None
        if short and sig.get("asset") != "proxy":
            no, short_note = self._short_ok(gw, st_ib, sym, qty, mode, now)
            if no:
                return {"status": "skipped", "why": no}
        stop = _tick(price * (1 - k * pct / 100))  # (where IBKR's trailing stop starts: his stop, when he gave one)
        offset = trail_offset(price)  # (its limit: this far past the stop)
        act = "SELL" if short else "BUY"
        # (1.510: a marketable limit in the regular session too. IBKR attaches a TRAIL LIMIT only to a limit or a stop-limit
        #  parent: 03.12.2026, the gold long's market entry was refused, "Error 328". It fills as one at the market would;
        #  one that doesn't is cancelled in 30 seconds, one partly filled in 5 minutes, its stop on what filled: ibkr_tick)
        limit = self.marketable(q, act)
        ids = gw.place_mentor(sym, act, qty, ("limit", limit), pct, lv["tp"], stop, offset)
        answer = {x: ids.pop(x) for x in ("status", "confirmed", "note", "warn") if x in ids}
        oca = ids.pop("oca", None)
        if answer.get("warn"):
            a.ibkr_alert("הסטופ / היעד של המנטור", answer["warn"], sym, now)
        key = f"mentor:{sym}:{sig['id']}"
        st_ib["orders"][key] = {"key": key, "strategy": "mentor", "symbol": sym, "side": "short" if short else "long", "qty": qty,
                                "stop": stop, "stop0": stop, "order": None, "ceiling": None, "target": lv["tp"], "rr": None,
                                "trail": None, "trail_pct": pct, "offset": offset, "oca": oca, "ids": ids, "status": "sent",
                                "sent": now, "units": round(add, 4),
                                "signal_day": dt.datetime.fromtimestamp(now, a_ny()).date().isoformat(), "mode": mode,
                                "manual": "mentor", "signal": sig["id"], "add": bool(sig.get("add")), "session": sess, "limit": limit, "ref": round(price, 4),
                                "his_stop": lv["his_stop"], "ib_status": answer.get("status"), "short_note": short_note,
                                "proxy": {"of": sig["underlying"], "symbol": sig["under_symbol"], "under": lv["under"], "basis": "his",
                                          "beta": lv["beta"], "beta_source": lv["beta_source"], "tp": lv["tp_under"],
                                          "stop": lv["his_under"]} if sig.get("asset") == "proxy" else None}
        log.warning("Mentor: %s %s %d shares (%s), trailing %.1f%% from %.2f%s", act, sym, qty, sess, pct, stop,
                    f", target {lv['tp']:.2f}" if lv["tp"] else "")
        return {"order": key, "qty": qty, "side": "short" if short else "long", "price": round(price, 2), "stop": stop,
                "trail_pct": pct, "target": lv["tp"], "his_stop": lv["his_stop"], "limit": limit, "under": lv["under"],
                "beta": lv["beta"], "at": "now" if sess == "open" else sess, "add": bool(sig.get("add"))}

    def _sell(self, gw, st_ib, mine, part, now, sig, sess="open", market=False, per_lot=False):
        """part of the mentor's shares in a symbol sold (a short's bought back; the latest first). In the session at the
        market, the stop and target then taken off (or made smaller), so nothing is ever sold twice. Before and after it
        a marketable limit in the bracket's OCA group (1.496): the stop and the target stay on the shares till it fills,
        and its fill takes as many off them; one not filled in EXT_STUCK seconds is cancelled (follow_exit). Each exit's
        answer from IBKR is checked: a refused one changes nothing."""
        sold, cancelled = 0, 0
        sent = [x for x in mine if x["status"] == "sent"]
        known = {}
        if sent:  # (1.512: an entry the minute's look hasn't seen fill yet may have: IBKR's word first)
            try:
                known = gw.orders() or {}
            except Exception as e:
                log.warning("Mentor: the orders before an exit: %s", e)
        for o in sent:
            x = known.get(o["ids"].get("parent")) or {}
            got = float(x.get("filled") or 0)
            if got > 0:  # (it filled, all or part: a position with its stop, sold with the rest below)
                if x.get("status") != "Filled":
                    try:
                        gw.cancel(o["ids"]["parent"])
                    except Exception:
                        pass
                o.update(status="open", filled=got, entry=round(float(x.get("avg_price") or o.get("limit") or o.get("ref") or 0), 4),
                         entry_day=dt.datetime.fromtimestamp(now, a_ny()).date().isoformat(), opened=now)
                continue
            if part >= 1 - 1e-9:  # (out before it came in: the entry cancelled)
                gw.cancel(o["ids"]["parent"])
                o.update(status="skipped", why="המנטור יצא לפני שנכנסנו")
                cancelled += 1
        held = [x for x in mine if x["status"] == "open" and (x.get("filled") or 0) > 0]
        total = sum(x["filled"] for x in held)
        # (1.512, the chaos review: never more than the account holds of it, in its side: a stop that fired a moment before
        #  his exit would make the sale a position the other way)
        if held:
            try:
                pos = float((gw.positions() or {}).get(sig["symbol"], (0.0,))[0])
            except Exception as e:
                raise NoGateway(f"קריאת הפוזיציות לפני היציאה: {type(e).__name__}: {e}")
            k = -1 if held[0].get("side") == "short" else 1
            total = min(total, max(0.0, pos * k))
        left = int(round(total * part)) if part < 1 - 1e-9 else int(total)
        takes = None
        if per_lot and part < 1 - 1e-9:  # (1.527: part of each lot, a half share rounded to selling; within what is held)
            takes, room = {}, int(total)
            for o in sorted(held, key=lambda x: -x["sent"]):
                t_ = min(int(math.floor(o["filled"] * part + 0.5)), room)
                takes[o["key"]], room = t_, room - t_
            left = sum(takes.values())
        if left < 1 and not cancelled:
            return {"status": "skipped", "why": "פחות ממניה אחת למכור" if not held or total > 0 else "אין מניות שלו בחשבון (הסטופ כבר יצא?)"}
        # (in the regular session at the market, its stop and target then taken off or made smaller: 1.512's limit in the
        #  OCA group there was undone by the chaos review: one not filled in a fast move was cancelled, his exit lost)
        q = self._quote(gw, sig["symbol"], now, sess) if held and left > 0 and sess != "open" else None
        for o in sorted(held, key=lambda x: -x["sent"]):
            if left <= 0:
                break
            take = min(o["filled"], left) if takes is None else takes.get(o["key"], 0)
            if take < 1:
                continue
            act = "BUY" if o.get("side") == "short" else "SELL"
            limit = self.marketable(q, act) if q else None
            oca = o.get("oca") if limit is not None else None
            if oca and o["ids"].get("target"):
                # (1.496, the re-review: outside the session the target is taken off first, so only the stop is in the group
                #  with the exit: a resting limit of the group can't hold the exit back. The shares keep their stop)
                gw.cancel(o["ids"]["target"])
                o["ids"]["target"], o["target"] = None, None
            sid = gw.exit_order(o["symbol"], act, take, limit, oca)["id"]
            if take >= o["filled"]:
                if not oca:  # (in the session: the sale is in, its stop and target off)
                    for leg in ("target", "stop"):
                        if o["ids"].get(leg):
                            gw.cancel(o["ids"][leg])
                o["ids"]["exit"], o["exit_sent"], o["exit_why"], o["exit_limit"], o["exit_oca"] = sid, now, "mentor", limit, bool(oca)
                o["exit_by"] = sig.get("id")  # (1.527: his message that took it out; the mirror book compares)
            else:  # (part of this order: its own record for the shares sold, the rest's stop made smaller)
                rest = o["filled"] - take
                if not oca:
                    for leg in ("target", "stop"):
                        if o["ids"].get(leg):
                            gw.modify(o["ids"][leg], totalQuantity=float(rest))
                k = f"{o['key']}:part{int(now)}"
                share = take / o["filled"]
                st_ib["orders"][k] = {**o, "key": k, "qty": take, "filled": take, "units": round((o.get("units") or 0) * share, 4),
                                      "risk_usd": round((o.get("risk_usd") or 0) * share, 2), "of": o["key"],
                                      "ids": {"parent": None, "exit": sid}, "exit_sent": now, "exit_why": "mentor", "exit_by": sig.get("id"),
                                      "exit_limit": limit, "exit_oca": bool(oca)}
                o.update(filled=rest, qty=rest, units=round((o.get("units") or 0) * (1 - share), 4),
                         risk_usd=round((o.get("risk_usd") or 0) * (1 - share), 2))
            sold += take
            left -= take
        log.warning("Mentor: %s out of %d shares (%s, %s)", sig["symbol"], sold, sig["kind"], sess)
        return {"sold": sold, "cancelled": cancelled, "at": "now" if sess == "open" else sess}

    # ---------- the minute's look at IBKR (atlas._ibkr_tick) ----------
    EXIT_LOST = 86400  # seconds an exit IBKR no longer lists (a reconnect forgets) waits before its executions decide

    def follow_exit(self, gw, orders, o, known, now, fill_of=None):
        """A mentor record with its exit out (1.496). Filled: the bracket's legs it joined taken off (the OCA group does
        it at IBKR; this is the second hand), and the minute's look closes it. A limit outside the session not filled in
        EXT_STUCK seconds: cancelled, said. Cancelled or refused: what filled of it closed apart, the rest back in the
        position (the stop never left it), and the record free for his next exit. One IBKR has forgotten (a reconnect)
        for EXIT_LOST seconds: its own executions (fill_of) decide, as for a cancelled one. True when it handled it."""
        x = known.get(o["ids"].get("exit"))
        if not x:
            if fill_of is None or now - (o.get("exit_sent") or now) < self.EXIT_LOST:
                return False
            f = fill_of(o["ids"]["exit"])
            if f is None:  # (the executions couldn't be read: another time)
                return False
            self._exit_back(o, orders, {"status": "Cancelled", "filled": f[0] if f else 0.0, "avg_price": f[1] if f else 0.0}, now)
            self.a.ibkr_alert("יציאה של המנטור שאינטראקטיב כבר לא מכירה", "נסגרה לפי הביצועים שלה" if f
                              else "לא נמצא לה ביצוע: המניות חזרו לפוזיציה, לבדוק באינטראקטיב", o["symbol"], now)
            return True
        a = self.a
        if x["status"] == "Filled":
            if o.get("exit_oca"):
                try:
                    if o.get("of"):  # (a part sold: its order's legs on the shares left)
                        base = orders.get(o["of"])
                        if base and base["status"] == "open":
                            for leg in ("stop", "target"):
                                i = (base.get("ids") or {}).get(leg)
                                if i and (known.get(i) or {}).get("status") in WORKING:
                                    gw.modify(i, totalQuantity=float(base["filled"]))
                    else:
                        for leg in ("stop", "target"):
                            i = o["ids"].get(leg)
                            if i and (known.get(i) or {}).get("status") in WORKING:
                                gw.cancel(i)
                except Exception as e:
                    log.warning("Mentor: the legs after the exit of %s: %s", o["key"], e)
            return False
        if x["status"] in DEAD:
            oca, ours = o.get("exit_oca"), o.get("exit_cancel")
            # (the stop or the target that filled, and took the exit's shares with it: the record's own, or for a part
            #  sold, its order's; then the cancel is the OCA group's work, not news)
            legs = dict(o.get("ids") or {})
            base = orders.get(o.get("of")) if o.get("of") else None
            ids = [legs.get(k_) for k_ in ("stop", "target")] + [((base or {}).get("ids") or {}).get(k_) for k_ in ("stop", "target")]
            took = any((known.get(i) or {}).get("status") == "Filled" for i in ids if i) or bool(base and base["status"] == "closed")
            self._exit_back(o, orders, x, now)
            if not ours and not took:  # (IBKR's own cancel or refusal: said; one in the session had its stop taken off)
                a.ibkr_alert("יציאה של המנטור בוטלה באינטראקטיב", f"{x['status']}{' · ' + x['why'] if x.get('why') else ''}"
                             + ("" if oca else ". הסטופ הוסר כשהיא נשלחה: לבדוק שיש סטופ על הפוזיציה"), o["symbol"], now)
            return True
        if o.get("exit_limit") and not o.get("exit_cancel") and now - (o.get("exit_sent") or now) > self.EXT_STUCK:
            try:
                gw.cancel(o["ids"]["exit"])
            except Exception as e:
                log.warning("Mentor: cancel of the exit %s: %s", o["key"], e)
            o["exit_cancel"] = now
            a.ibkr_alert("יציאה של המנטור מחוץ לשעות המסחר לא התמלאה",
                         f"לימיט ${o['exit_limit']:,.2f} לא התמלא תוך {self.EXT_STUCK // 60} דקות: בוטל. הסטופ הנגרר נשאר על הפוזיציה", o["symbol"], now)
        return False

    def _exit_back(self, o, orders, x, now):
        """An exit cancelled or refused at IBKR: its filled part a closed record, the rest of its shares back."""
        from .atlas import side_of
        k = side_of(o)
        f = min(float(x.get("filled") or 0), float(o["filled"]))
        price = x.get("avg_price") or 0.0
        fee = lambda n: 2 * max(1.0, 0.005 * n)
        closed = lambda r, n, exit_, why: r.update(status="closed", filled=n, qty=n, exit=round(exit_, 2), why=why, closed=now,
                                                   pnl=round((exit_ - r["entry"]) * k * n - fee(n), 2))
        if o.get("of"):  # (a part sold of an order: what didn't sell goes back to it)
            base = orders.get(o["of"])
            if base and base["status"] == "closed" and base.get("exit"):  # (its stop took them all meanwhile)
                closed(o, o["filled"], base["exit"], base.get("why") or "stop")
                return
            back = o["filled"] - f
            if base and base["status"] == "open" and back > 0:
                share = back / o["filled"]
                base.update(filled=base["filled"] + back, qty=(base.get("qty") or 0) + back,
                            units=round((base.get("units") or 0) + (o.get("units") or 0) * share, 4),
                            risk_usd=round((base.get("risk_usd") or 0) + (o.get("risk_usd") or 0) * share, 2))
            if f > 0:
                o["units"] = round((o.get("units") or 0) * f / o["filled"], 4)
                closed(o, f, price, "mentor")
            else:
                o.update(status="skipped", filled=0, why="היציאה לא התמלאה: המניות חזרו לפוזיציה", closed=now)
        else:
            if f >= o["filled"] - 1e-9 and f > 0:  # (all of it went out)
                closed(o, o["filled"], price, o.get("exit_why") or "mentor")
                return
            if f > 0:  # (what filled of it: a closed record of its own; the order keeps the rest, under its stop)
                key = f"{o['key']}:out{int(now)}"
                share = f / o["filled"]
                orders[key] = {**o, "key": key, "ids": {"parent": None}, "units": round((o.get("units") or 0) * share, 4),
                               "risk_usd": round((o.get("risk_usd") or 0) * share, 2)}
                closed(orders[key], f, price, "mentor")
                o.update(filled=o["filled"] - f, qty=(o.get("qty") or o["filled"]) - f,
                         units=round((o.get("units") or 0) * (1 - share), 4), risk_usd=round((o.get("risk_usd") or 0) * (1 - share), 2))
            o["ids"].pop("exit", None)
            for f_ in ("exit_sent", "exit_why", "exit_limit", "exit_oca", "exit_cancel"):
                o.pop(f_, None)

    def fix_stop(self, gw, o, known, now):
        """An entry ended after part of it filled (1.496: our five minutes outside the session, or IBKR's day ending): its
        trailing stop (and target) on the shares that filled; one IBKR no longer holds placed again, in the record's OCA
        group."""
        from .ibkr import trail_offset
        if self._off(o):  # (1.590: his gold the owner's by hand: no stop of ours placed or changed, no mail: his order)
            log.warning("Mentor: gold entry %s ended part filled (%s): its stop left to the owner", o.get("symbol"), o.get("filled"))
            return
        n = float(o["filled"])
        st = (known.get(o["ids"].get("stop")) or {}).get("status")
        try:
            if st in WORKING:
                for leg in ("stop", "target"):
                    i = o["ids"].get(leg)
                    if i and (known.get(i) or {}).get("status") in WORKING:
                        gw.modify(i, totalQuantity=n)
                return
            target = (known.get(o["ids"].get("target")) or {}).get("status") in WORKING
            act = "BUY" if o.get("side") == "short" else "SELL"
            # (always in the record's OCA group, its target there or not: an exit outside the session joins it)
            o["ids"]["stop"] = gw.place_trail(o["symbol"], act, n, o.get("trail_pct") or self.trail_pct(), o["stop"],
                                              o.get("offset") or trail_offset(o.get("entry") or o["stop"]), o.get("oca"))
            if target:
                gw.modify(o["ids"]["target"], totalQuantity=n)
            self.a.ibkr_alert("הסטופ של המנטור הוצב מחדש", f"הכניסה התמלאה חלקית ({n:g} מניות) ובוטלה: סטופ נגרר חדש על המניות שנכנסו",
                              o["symbol"], now)
        except Exception as e:
            self.a.ibkr_alert("הסטופ של המנטור אחרי כניסה חלקית", f"{type(e).__name__}: {e}. לבדוק שיש סטופ על {o['symbol']}", o["symbol"], now)

    # ---------- every few seconds (its own thread) ----------
    def loop(self, stop):
        """poll() every second, on a thread of its own (1.496: Yahoo's reads never hold Atlas' second loop)."""
        while not stop.is_set():
            try:
                self.poll()
            except Exception as e:
                log.warning("Mentor prices: %s", e)
            stop.wait(1)

    def watch(self):
        """The stocks whose prices the armed signals wait on (IBKR's stream in the session; a proxy's underlying is
        poll()'s)."""
        armed = {s["symbol"] for s in self._state()["signals"].values() if s["status"] == "armed" and s.get("symbol")
                 and s.get("asset") != "proxy"}
        # (1.512: the funds of gold and NASDAQ, and their live ones, always streamed in the session: an entry's price and an
        #  underlying's are there at the signal's second, not 2-4 seconds of a new line later)
        return armed | {PROXIES[u][0] for u in ("GOLD", "NASDAQ", "SPX", "DOW", "RUSSELL", "OIL")} | set(UNDER_LIVE.values())

    def _trigger_price(self, s, now):
        """The price an armed signal's level is in, when fresh: a proxy's underlying's, else the stock's."""
        if s.get("asset") == "proxy":
            live = self._under_live(s.get("under_symbol"), now)  # (1.512: the live fund's second, not Yahoo's minutes)
            if live:
                return live
            q = self.uq.get(s.get("under_symbol"))
            return his_px(s.get("under_symbol"), q["price"]) if q and now - q["read"] <= 60 and now - q["ts"] <= self.UNDER_STALE else None
        q = self.a.quotes.get(s["symbol"])
        return q["price"] if q and now - q.get("ts", 0) <= 30 else None

    def _ibkr_quote(self, sym, now):
        gw = self.a.ibkr
        if gw is None or not getattr(gw, "connected", lambda: False)():
            return None
        try:
            return gw.quote(sym, now)
        except Exception:
            return None

    def _fill_refs(self, sigs, now):
        """The prices of a signal's arrival not known then (no I/O in receive()): read here within seconds, Yahoo's
        for an underlying, IBKR's (else Yahoo's) for an ETF / a stock; tried every 30 seconds for 10 minutes."""
        for s in sigs:
            ref = s.get("ref")
            if (not ref or (ref.get("under") and ref.get("etf")) or now - s["ts"] > 600
                    or now - self.ref_tried.get(s["id"], 0) < 30):
                continue
            self.ref_tried[s["id"]] = now
            got = dict(ref)
            try:
                if not got.get("etf"):
                    q = self._ibkr_quote(s["symbol"], now) or self.fetch(s["symbol"])
                    got["etf"] = q["price"]
                if not got.get("under"):
                    got["under"] = his_px(s["under_symbol"], self.fetch(s["under_symbol"])["price"]) if s.get("asset") == "proxy" else got["etf"]
            except Exception as e:
                log.warning("Mentor: the prices of %s at its arrival: %s", s.get("symbol"), e)
            if got != ref:
                with self.lock:
                    st = self._state()
                    x = st["signals"].get(s["id"])
                    if x is not None:
                        x["ref"] = {**(x.get("ref") or {}), **{k: v for k, v in got.items() if v}}
                        self._save(st)

    def poll(self, now=None):
        """Every few seconds (its own thread): the arrival prices of new signals; then, in a session, the prices the armed
        signals wait on that IBKR's stream doesn't bring, read every POLL seconds (a proxy's underlying from Yahoo; a
        stock's outside the regular session from IBKR, else Yahoo), and the held positions' outside the session (the
        watchdog's); the watchdog; and the armed and the queued against the prices (tick)."""
        now = now or time.time()
        if now - self.polled < self.POLL_EVERY:
            return []
        self.polled = now
        try:  # (1.531: the relay's heartbeat and canary; detection only)
            self.relay.watch(now)
        except Exception as e:
            log.warning("Mentor relay: %s", e)
        sess = self.session(now)
        sigs = [s for s in self._state()["signals"].values() if s["status"] in ("armed", "queued", "waiting", "go", "running")]
        self._fill_refs(sigs, now)
        try:  # (1.527: the mirror book, in the shadow: never an order)
            self.book.tick(now)
        except Exception as e:
            log.warning("Mentor book: %s", e)
        try:  # (1.533: his messages at night, IBKR's quote at them and the 04:00 order's price; never an order)
            self.night.tick(now)
        except Exception as e:
            log.warning("Mentor night: %s", e)
        if sess == "closed":
            self.breach.clear()
            return []
        for ysym in UNDER_LIVE:  # (1.512: measured ahead, every RATIO_EVERY: never at the signal's second)
            try:
                self.measure_ratio(ysym, now)
            except Exception as e:
                log.warning("Mentor: the ratio of %s: %s", ysym, e)
        live = [s for s in sigs if s["status"] in ("armed", "queued")]
        for s in live:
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
                q = self._ibkr_quote(sym, now)
                if not q:
                    x = self.fetch(sym)
                    q = {"price": x["price"], "ts": now, "bars": [], "source": "yahoo"} if now - x["ts"] <= 120 else None
                if q:
                    self.a.quotes[sym] = q
            except Exception as e:
                log.warning("Mentor: the price of %s: %s", sym, e)
        try:
            self.guard(now, sess)
        except Exception as e:
            log.warning("Mentor watchdog: %s", e)
        return self.tick(now) if live else []

    def _held(self, mode):
        st_ib = self.a._get("ibkr", {"orders": {}})
        return [o for o in st_ib["orders"].values() if o.get("strategy") == "mentor" and o["status"] == "open"
                and o.get("mode", "paper") == mode and (o.get("filled") or 0) > 0 and not o.get("exit_sent")
                and o.get("trail_pct") and not self._off(o)]  # (1.590: his gold the owner's by hand: never touched)

    def guard(self, now, sess=None):
        """The watchdog (1.496): a mentor position whose price stays past its stop by more than the stop's limit offset
        for WATCH_FOR seconds while IBKR still holds it (a trailing stop that didn't fire, or fired and its limit didn't
        fill) is taken out by a marketable exit, and the owner told. Outside the session its price is IBKR's, read here."""
        sess = sess or self.session(now)
        if sess == "closed":
            return []
        mode = self.a.settings().get("ibkr_mode", "paper")
        recs = self._held(mode)
        by = {}
        for o in recs:
            by.setdefault(o["symbol"], []).append(o)
        for sym in list(self.breach):
            if sym not in by:
                self.breach.pop(sym)
        keys = {o["key"] for o in recs}
        for key in list(self.his_breach):
            if key not in keys:
                self.his_breach.pop(key)
        for key in list(self.best):
            if key not in keys:
                self.best.pop(key)
        out = []
        for sym, os_ in by.items():
            if sess != "open" and now - self.read.get(sym, 0) >= self.POLL:
                self.read[sym] = now
                q = self._ibkr_quote(sym, now)
                if q:
                    self.a.quotes[sym] = q
            q = self.a.quotes.get(sym)
            fresh = q and now - q.get("ts", 0) <= 60
            # (1.512, the owner: HIS stop honoured, IBKR's trailing 5% kept under it as the net) each trade whose price is
            # past his stop for HIS_FOR seconds is taken out at once: a proxy's on the underlying's live price (his level is
            # in it), else the fund's / the stock's
            hit = []
            for o in os_:
                if fresh:  # (1.522: where IBKR's trailing stop may be, for his stop moved)
                    b, kk = self.best.get(o["key"]), (-1 if o.get("side") == "short" else 1)
                    if b is None or (q["price"] - b) * kk > 0:
                        self.best[o["key"]] = q["price"]
                if now - self.his_skip.get(o["key"], 0) < 60:
                    continue
                past = self._his_past(o, q["price"] if fresh else None, now)
                if not past:
                    self.his_breach.pop(o["key"], None)
                    continue
                if now - self.his_breach.setdefault(o["key"], now) >= self.HIS_FOR:
                    hit.append((o, past))
            if hit:
                for o, _ in hit:
                    self.his_breach.pop(o["key"], None)
                out.append(sym)
                self._his_exit(sym, hit, mode, now, sess)
                os_ = [o for o in os_ if o["key"] not in {h["key"] for h, _ in hit}]
                if not os_:
                    continue
            if not fresh:
                continue
            k = -1 if os_[0].get("side") == "short" else 1
            stop = (max if k > 0 else min)(o["stop"] for o in os_)
            off = max(o.get("offset") or 0.05 for o in os_)
            if (stop - q["price"]) * k <= off:
                self.breach.pop(sym, None)
                continue
            since = self.breach.setdefault(sym, now)
            if now - since < self.WATCH_FOR:
                continue
            self.breach.pop(sym, None)
            out.append(sym)
            self._watchdog_exit(sym, q["price"], stop, mode, now, sess)
        return out

    def _his_past(self, o, price, now):
        """(1.512) Is the price past HIS stop on this trade? (the price, the level) or None. A proxy's on the
        underlying's live price against his level in it; else (or without it) the fund's price against his level mapped."""
        k = -1 if o.get("side") == "short" else 1
        if o.get("stop") and o.get("his_stop") and (o["stop"] - o["his_stop"]) * k >= -0.01:
            # (1.520, the chaos review: IBKR's trailing stop starts at his (and only tightens): its exit is the one, a
            #  market sale beside it at the same level could sell twice; the 2 minutes' watchdog stays the net)
            return None
        px = o.get("proxy") or {}
        if px.get("stop") and px.get("symbol"):
            u = self._under_live(px["symbol"], now)
            if u:
                return (u, px["stop"]) if (px["stop"] - u) * k > 0 else None
        if o.get("his_stop") and price:
            return (price, o["his_stop"]) if (o["his_stop"] - price) * k > 0 else None
        return None

    def _his_exit(self, sym, hit, mode, now, sess):
        """(1.512) His trades in a symbol whose price passed his stop: taken out (only what IBKR holds), the owner told."""
        a = self.a
        want = {o["key"] for o, _ in hit}
        try:
            with a.ib_lock:
                gw = a._gateway()
                st_ib = a._get("ibkr", {"orders": {}})
                mine = [o for o in self._orders(st_ib, sym, mode) if o["status"] == "open" and o["key"] in want
                        and not o.get("exit_sent")]
                if not mine:
                    return None
                try:
                    done = self._sell(gw, st_ib, mine, 1.0, now, {"symbol": sym, "kind": "exit", "his_stop": True}, sess)
                finally:
                    a._set("ibkr", st_ib)
            if done.get("status") == "skipped":  # (IBKR holds none: its stop did it, or the owner; not again for a minute)
                for k in want:
                    self.his_skip[k] = now
                return done
        except Exception as e:
            for k in want:
                self.his_skip[k] = now
            a.ibkr_alert("הסטופ של המנטור נגע, והיציאה נכשלה", f"{type(e).__name__}: {e}. לסגור את {sym} ידנית "
                         "(הסטופ הנגרר של אינטראקטיב עדיין עליה)", sym, now, key=f"his-fail:{sym}")
            return None
        (price, level) = hit[0][1]
        a.ibkr_alert("הסטופ של המנטור נגע: נשלחה יציאה", f"המחיר {price:,.2f} עבר את הסטופ שלו {level:,.2f}"
                     f" · {done.get('sold', 0)} מניות", sym, now, key=f"his:{sym}:{int(now)}")
        return done

    def _watchdog_exit(self, sym, price, stop, mode, now, sess):
        a = self.a
        try:
            with a.ib_lock:
                gw = a._gateway()
                held = gw.positions() or {}
                st_ib = a._get("ibkr", {"orders": {}})
                mine = [o for o in self._orders(st_ib, sym, mode) if o["status"] == "open"]
                k = -1 if mine and mine[0].get("side") == "short" else 1
                if not mine or (held.get(sym) or (0.0,))[0] * k <= 0:
                    return None  # (IBKR no longer holds it: the stop did its work)
                try:
                    done = self._sell(gw, st_ib, mine, 1.0, now, {"symbol": sym, "kind": "exit"}, sess, market=True)
                finally:
                    a._set("ibkr", st_ib)
        except Exception as e:
            a.ibkr_alert("הסטופ של המנטור לא בוצע, וגם היציאה נכשלה", f"{type(e).__name__}: {e}. לסגור את {sym} ידנית", sym, now)
            return None
        a.ibkr_alert("הסטופ של המנטור לא בוצע: נשלחה יציאה", f"המחיר ${price:,.2f} עבר את הסטופ ${stop:,.2f} כבר {self.WATCH_FOR // 60} דקות"
                     f" · {done.get('sold', 0)} מניות", sym, now)
        return done

    def tick(self, now=None):
        """The armed signals against the prices now, in the session and in the pre-market and after the close: each
        reached, done; the queued ones sent once a session is on; the stale ones let go (waiting too long for the owner,
        armed too many days, queued past QUEUE_MAX, "running" past RUNNING_MAX: a restart cut it)."""
        now = now or time.time()
        due, changed, cut = [], False, []
        live = self.session(now) != "closed"
        with self.lock:
            st = self._state()
            for s in st["signals"].values():
                if s["status"] in ("waiting", "armed", "queued", "unsupported", "off") and self._off(s):
                    s.update(status="ignored", why=OFF_WHY, done=now)  # (1.590: his gold pending order let go, never sent)
                    changed = True
                elif s["status"] == "waiting" and now - s.get("wait_from", s["ts"]) > self.WAIT:
                    s.update(status="expired", why="לא אושר תוך שעה")
                    changed = True
                elif s["status"] == "running" and now - s.get("started", s["ts"]) > self.RUNNING_MAX:
                    s.update(status="error", why=("הזזת הסטופ נקטעה באמצע (הפעלה מחדש?): לבדוק באינטראקטיב איפה הסטופ"
                                                  if s.get("kind") == "stop" else "נקטע באמצע (הפעלה מחדש?): לבדוק באינטראקטיב אם נשלח"),
                             done=now)
                    changed = True
                    cut.append(s)
                elif s["status"] == "queued" and s.get("go_retry") and now - s.get("retry_from", s["ts"]) >= self.GO_RETRY:
                    s.update(status="error", why=(s.get("why") or "")[:200] + " · נכשל במשך 5 דקות", done=now)
                    changed = True
                    cut.append(s)
                elif s["status"] == "queued":
                    most = self.QUEUE_ENTRY_MAX if s["kind"] == "enter" else self.QUEUE_MAX
                    if now - s["ts"] > most:
                        s.update(status="expired", why=f"חיכה בתור יותר מ-{most // 3600} שעות")
                        changed = True
                    elif live and now >= s.get("retry_at", 0):
                        due.append(s["id"])
                elif s["status"] == "armed":
                    # (1.527: his pending order is off at his trading day's end, 17:00 New York (TRIGGER_DAYS for one
                    #  armed before)); "לא נתפס" takes it off before (receive)
                    if ((s["kind"] in ("enter", "flip") and now >= (s.get("expires") or s["ts"] + self.TRIGGER_DAYS * 86400))
                            or (s.get("expires") and now >= s["expires"])):
                        s.update(status="expired", why="המחיר לא הגיע עד סוף יום המסחר שלו (17:00 ניו יורק)"
                                 if s.get("expires") else f"המחיר לא הגיע תוך {self.TRIGGER_DAYS} ימים")
                        changed = True
                        continue
                    T = s["trigger"]
                    edge = None
                    if T.get("candle"):  # ("עם סגירת נר שעתי": looked at only as its candle closes)
                        edge = self.candle_edge(T["candle"], now)
                        if edge is None or s.get("candle_seen") == edge:
                            continue
                    price = self._trigger_price(s, now) if live and now >= s.get("retry_at", 0) else None
                    if price is None:
                        continue
                    if edge is not None:
                        s["candle_seen"] = edge
                        changed = True
                    if (T["dir"] == "above" and price > T["price"]) or (T["dir"] == "below" and price < T["price"]):
                        due.append(s["id"])
            if changed:
                self._save(st)
        for s in cut:
            self.a.ibkr_alert("איתות של המנטור נקטע", f"{s.get('what')}: נשאר 'נשלח' יותר מ-{self.RUNNING_MAX // 60} דקות", s.get("symbol"), now)
        for sid in due:
            self.execute(sid, now)
        return due

    CANDLE_SEEN = 120  # seconds after a candle's close its price is taken for the close (1.527)

    @classmethod
    def candle_edge(cls, size, now):
        """(1.527) The close of his candle that `now` is just after (within CANDLE_SEEN seconds), as a time, else None:
        15 minutes / an hour on the clock of New York, 4 hours from the futures' 18:00 open, a day at 17:00."""
        t = dt.datetime.fromtimestamp(now, a_ny())
        if size == "15m":
            e = t.replace(minute=t.minute - t.minute % 15, second=0, microsecond=0)
        elif size == "4h":
            e = t.replace(minute=0, second=0, microsecond=0)
            e -= dt.timedelta(hours=(e.hour - 18) % 4)
        elif size == "1d":
            e = t.replace(hour=17, minute=0, second=0, microsecond=0)
            if e > t:
                e -= dt.timedelta(days=1)
        else:
            e = t.replace(minute=0, second=0, microsecond=0)
        return e.timestamp() if 0 <= now - e.timestamp() <= cls.CANDLE_SEEN else None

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
                         "qty": None, "kind": "trigger" if T else "market", "entry": None,
                         "trail": None if _his_stop_words(s) else pct, "his": _his_stop_words(s) or None, "target": None,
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
                "proxies": {u: {"etf": e, "under": y, "name": PROXY_NAMES[u]} for u, (e, y, _) in PROXIES.items()},
                "videos": self._videos_view(), "book": self._book_view(), "multi": self._multi_view(), "night": self._night_view(),
                "relay": self._relay_view(now=None),
                "unclear": list(reversed((self.a._get("mentor_unclear", []) or [])[-20:]))}

    def _relay_view(self, now=None):
        try:
            return self.relay.view(now)
        except Exception as e:
            log.warning("mentor relay view: %s", e)
            return None

    def _night_view(self):
        try:
            return self.night.view()
        except Exception as e:
            log.warning("mentor night view: %s", e)
            return None

    def _multi_view(self):
        try:
            return self.multi.view()
        except Exception as e:
            log.warning("mentor multi view: %s", e)
            return None

    def _book_view(self):
        try:
            return self.book.view()
        except Exception as e:
            log.warning("mentor book view: %s", e)
            return None

    def _videos_view(self):
        """(1.517) His videos' card, information only (mentor_video.py)."""
        V = getattr(self.a, "videos", None)
        if V is None:
            return None
        try:
            return V.view()
        except Exception as e:
            log.warning("mentor videos view: %s", e)
            return None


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


# ---------- the mail's buttons (1.512) ----------
# The owner, 04.12.2026: "every mail that needs my decision: approve / decline buttons in it". A button is a link to
# /m/act with a token: the signal, the choice and when it stops being good, signed with a key from the dashboard's
# password (POLYBOT_PASSWORD: a new password makes every link sent before it void). It opens a page that says what it
# will do, and only its button (a POST) does it: a mail scanner that opens links does nothing.
ACT_PATH = "/m/act"


def _act_key(password=None):
    pw = password if password is not None else (os.environ.get("POLYBOT_PASSWORD") or "")
    return hashlib.sha256(b"polybot-mentor-act-v1|" + pw.strip().encode()).digest()


def act_token(sig_id, choice, exp, password=None):
    """A button's token: base64 of "id|choice|until", a dot, its signature."""
    msg = f"{sig_id}|{choice}|{int(exp)}".encode()
    mac = hmac.new(_act_key(password), msg, hashlib.sha256).hexdigest()[:40]
    return base64.urlsafe_b64encode(msg).decode().rstrip("=") + "." + mac


def act_check(token, now=None, password=None):
    """A button's token read back: (signal id, choice); ValueError when it isn't one of ours or is past its time."""
    now = now or time.time()
    try:
        body, mac = str(token or "").split(".", 1)
        msg = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        sig_id, choice, exp = msg.decode().rsplit("|", 2)
        exp = int(exp)
    except (ValueError, UnicodeDecodeError):
        raise ValueError("קישור לא תקין")
    good = hmac.new(_act_key(password), msg, hashlib.sha256).hexdigest()[:40]
    if not hmac.compare_digest(good.encode(), mac.encode()):
        raise ValueError("קישור לא תקין")
    if now > exp:
        raise ValueError("הקישור פג תוקף: האיתות כבר לא ממתין")
    if choice not in ("yes", "no", "long", "short", "toward", "away"):
        raise ValueError("קישור לא תקין")
    return sig_id, choice


def fetch_at(symbol, ts):
    """A Yahoo symbol's price at a moment (unix seconds): the close of its last minute bar at or before it, within 5
    minutes (1.512, an underlying's ratio to its live fund); None when there's none."""
    res = _chart(symbol, "range=1d&interval=1m&includePrePost=true")
    q = res["indicators"]["quote"][0]
    best = None
    for i, t in enumerate(res.get("timestamp") or []):
        c = q["close"][i]
        if c is not None and t <= ts + 30 and ts - t <= 300:
            best = float(c)
    return best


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
