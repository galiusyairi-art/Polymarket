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
PROXIES = {"GOLD": ("GLD", "GC=F", 1.0), "BTC": ("BITX", "BTC-USD", 2.0), "ETH": ("ETHU", "ETH-USD", 2.0),
           "SILVER": ("AGQ", "SI=F", 2.0), "NASDAQ": ("TQQQ", "NQ=F", 3.0), "SPX": ("SPXL", "ES=F", 3.0),
           "DOW": ("UDOW", "YM=F", 3.0), "RUSSELL": ("TNA", "RTY=F", 3.0), "OIL": ("USO", "CL=F", 1.0)}
# (his other names for them, in English)
PROXY_ALIAS = {"BTCUSD": "BTC", "MBT": "BTC", "XAUUSD": "GOLD", "GC": "GOLD", "MGC": "GOLD", "SI": "SILVER",
               "NQ": "NASDAQ", "MNQ": "NASDAQ", "NAS100": "NASDAQ", "US100": "NASDAQ",
               "ES": "SPX", "MES": "SPX", "SPX500": "SPX", "US500": "SPX", "SP500": "SPX", "YM": "DOW", "MYM": "DOW",
               "US30": "DOW", "RTY": "RUSSELL", "M2K": "RUSSELL", "US2000": "RUSSELL", "CL": "OIL", "MCL": "OIL",
               "WTI": "OIL", "USOIL": "OIL"}
PROXY_NAMES = {"GOLD": "זהב", "BTC": "ביטקוין", "ETH": "אתריום", "SILVER": "כסף", "NASDAQ": 'נאסד"ק', "SPX": "S&P 500",
               "DOW": "דאו", "RUSSELL": "ראסל", "OIL": "נפט"}
# (1.512) An underlying's price now from a fund IBKR streams in real time (Yahoo's gold and NASDAQ futures are ~10 minutes
# late): the fund's price x the underlying's own ratio to it, measured at one moment (RATIO_EVERY)
UNDER_LIVE = {"GC=F": "GLD", "NQ=F": "QQQ", "ES=F": "SPY", "YM=F": "DIA", "RTY=F": "IWM", "CL=F": "USO"}
# A measured beta is kept within these (a daily close's hour differs between the ETF and its underlying, crypto's
# especially, which pulls the slope down; the three 2x funds are 2x by construction, GDX's is the miners' own)
BETA_BOUNDS = {"GDX": (0.8, 3.0), "GLD": (0.8, 1.2), "BITX": (1.5, 2.5), "ETHU": (1.5, 2.5), "AGQ": (1.5, 2.5),
               "TQQQ": (2.5, 3.3), "SPXL": (2.5, 3.3), "UDOW": (2.5, 3.3), "TNA": (2.5, 3.3), "USO": (0.9, 1.1)}

# Futures and crypto he trades in his futures channel: recognised; the four above traded through their ETF, the rest not
# yet (the indices, oil).
ASSETS = {"ביטקוין": "BTC", "ביטקויין": "BTC", "ביטכוין": "BTC", "אתריום": "ETH", "את'ריום": "ETH", "זהב": "GOLD",
          "כסף מתכת": "SILVER", "נסדק": "NASDAQ", "נאסדק": "NASDAQ", 'נאסד"ק': "NASDAQ", "נסדאק": "NASDAQ",
          "אס אנד פי": "SPX", "אסנדפי": "SPX", "אס אנד פי 500": "SPX", "דאו": "DOW", "דאו ג'ונס": "DOW", "ראסל": "RUSSELL",
          "נפט": "OIL"}
FUTURES = {"BTC", "ETH", "GOLD", "SILVER", "NASDAQ", "SPX", "DOW", "RUSSELL", "OIL", "ES", "MES", "NQ", "MNQ", "YM",
           "MYM", "RTY", "M2K", "GC", "MGC", "SI", "CL", "MCL", "MBT", "XAUUSD", "BTCUSD", "US30", "NAS100", "SPX500",
           "US500", "US2000", "SP500"}
NOT_TICKERS = {"STOP", "TP", "SL", "EVERYONE", "HERE", "ATH", "ATL", "EMA", "SMA", "MA", "VWAP", "RSI", "MACD", "ATR",
               "AM", "PM", "OK", "LOL", "THE", "AND", "OR", "IF", "IN", "OUT", "LONG", "SHORT", "BUY", "SELL", "RISK",
               "TARGET", "ENTRY", "USD", "NYSE", "SEC", "FOMC", "CPI", "PPI", "FED", "ETF", "IPO", "CEO", "AI", "TPS",
               "RR", "R", "BE", "TO", "AT", "HOD", "LOD", "PT"}
NUM = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
SIZES = (("שני שליש", 2 / 3), ("כמות כפולה", 2.0), ("כפולה", 2.0), ("כמות מלאה", 1.0), ("מלאה", 1.0),
         ("חצי", 0.5), ("שליש", 1 / 3), ("שלי ש", 1 / 3), ("רבע", 0.25), ("קטנה", 0.25), ("קטן", 0.25))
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
MOVE_NOT = re.compile(r"\?|(?<![א-ת])ו?(?:לא|אל|אין)\s|מי ש(?:רוצה|מעוניין)|למי ש|אפשר ל|רשות")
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


def parse(text, context=None):
    """One message into what it asks: {"kind": enter / reduce / exit / cancel / unclear / info, "symbol", "asset":
    stock / future, "side": long / short, "side_said", "size" (of the owner's size for a trade; None: not said),
    "trigger": {"dir": above / below, "price"} or None, "stop", "stop_pts", "tp", "tp_pts", "risk_pct",
    "detailed"}; an entry that adds to what is held ("הוספה", "מוסיף", "מחזיר") has "add", an exit of his last trade
    only ("עסקה אחרונה יש לסגור") "last" (1.510). context: the symbol of his last message: a way out without a symbol ("אסגור", "הפחתתי") is about it
    ("assumed"). An entry without one never is (1.496; the owner, 01.12.2026: "obviously not to enter, he didn't write
    the symbol; it's usually a mistake and then he corrects it"): it is "unclear", no_symbol, and waits."""
    t = re.sub(r"(?<![א-ת])י ש(?![א-ת])", "יש", _clean(text))  # ("י ש לסגור", 04.12.2026)
    syms = tickers(t)
    out = {"kind": "info", "symbol": None, "asset": "stock", "side": "long", "size": size_of(t), "trigger": None,
           "stop": None, "stop_pts": None, "tp": None, "tp_pts": None, "risk_pct": None, "detailed": False}
    out["stop_pct"] = None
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
    m = ABOVE.search(t)
    if m:
        out["trigger"] = {"dir": "above", "price": _num(m.group(1))}
    m = BELOW.search(t)
    if m and not out["trigger"]:
        out["trigger"] = {"dir": "below", "price": _num(m.group(1))}
    out["detailed"] = bool((out["stop"] or out["stop_pts"] or out["stop_pct"]) and (out["risk_pct"] or "כניסה" in t))
    action = ("exit" if EXIT.search(t) else "reduce" if REDUCE.search(t)
              else "enter" if ENTER.search(SIDE_OTHER.sub(" ", t)) else None)  # ("הדאו בשורט כבר" is no entry: 1.520)
    # (1.510) his cancel comes first ("זהב ביטול שורט" names a side, never an entry); a way out said in the negative, or a
    # cancel of his stop / target, is no action: it waits for the owner
    if CANCEL.search(t) and not CANCEL_LEG.search(t):
        action = "cancel" if TRADE.search(t) or len(t.strip()) <= 60 else None
    if action == "exit" and out["size"] is not None and out["size"] < 1 and not re.search(r"הכל|מלאה|כולה|את כל", t):
        action = "reduce"  # ("סוגר חצי": half of it closed, never all: 1.510)
        out.update(part=out["size"], size=None)
    if NEG.search(t) and action in ("exit", "reduce", "cancel"):
        action = None
    if action == "exit" and LAST.search(t):
        out["last"] = True
    elif action == "exit" and FIRST.search(t):  # (1.512: "עסקה ראשונה יש לסגור": his first trade(s) only)
        m = FIRST.search(t)
        out["first"] = int(m.group(1) or 1)
    elif action == "reduce" and (LAST.search(t) or FIRST.search(t)):  # (a part of his last trade: not followed by itself)
        action = None
    if action == "enter" and ADD.search(t) and (out["detailed"] or out["side_said"] or out["size"] is not None):
        out["add"] = True  # ("מחזיר סטופ לכניסה" is no add: an add names its side, its size, or is a detailed signal)
    out["template"] = bool(("כניסה" in t or out["trigger"]) and (out["stop"] or out["stop_pts"] or out["stop_pct"]) and out["risk_pct"])
    if action in (None, "enter") and not out["template"] and STOP_MOVE.search(t):
        action = None  # (1.510: a stop moved is never an entry; it waits for the owner as "unclear", with its reason)
        # (1.512: one with its stop said and its distance (points, or his entry itself) is a stop moved, "stop": for the
        #  owner's yes in the mail, the level worked out for each of his trades it names)
        pts = MOVE_PTS.search(t)
        if re.search(r"סטופ|STOP", t, re.I) and (pts or BREAKEVEN.search(t)):
            m = FIRST.search(t)
            after = t[pts.end():pts.end() + 25] if pts else ""  # (1.522: the side his points are of, right after them)
            out["move"] = {"pts": _num(pts.group(1)) if pts else 0.0,
                           "dir": "above" if re.search(r"מעל", after) else "below" if re.search(r"מתחת", after) else None,
                           "which": ("first", int(m.group(1) or 1)) if m else "last" if LAST.search(t) else "all"}
            action = "stop"
    rp = out["risk_pct"]
    out["review"] = ("סימן שאלה בהודעה" if "?" in t else "שלילה לפני הכיוון" if NEG_SIDE.search(t)
                     else "מילים של הזזת סטופ" if STOP_MOVE.search(t) else "הודעה ארוכה: אולי נקטעה בדרך" if len(text or "") >= TRUNCATED
                     else f"סיכון {rp:g}% מחוץ לטווח {RISK_RANGE[0]:g}-{RISK_RANGE[1]:g}%" if rp is not None and not RISK_RANGE[0] <= rp <= RISK_RANGE[1]
                     else None)
    if INFO.search(t) and not out["detailed"]:
        return out
    if (VIDEO.search(text or "") and action is None and not out["template"] and not out["detailed"] and not out["trigger"]
            and out["size"] is None and not any(out[k] for k in ("stop", "stop_pts", "stop_pct", "tp", "tp_pts", "risk_pct"))):
        out["video"] = True  # (1.516: a video / live post with nothing of a trade in it: information, never entry buttons)
        return out
    if not syms and context and action in ("exit", "reduce", "cancel", "stop"):
        syms = [context]
        out["assumed"] = context
    if not syms:
        if out["detailed"] or (action == "enter" and any(out[k] for k in ("stop", "stop_pts", "stop_pct", "tp", "tp_pts", "risk_pct", "trigger", "size"))):
            out.update(kind="unclear", no_symbol=True)
        return out
    # (1.512: "נסדק יש לסגור שורט, מעדיף להתמקד בזהב": a way out of the one he leaves; the one he turns to (right after the
    #  focus word) is never it. More than one left: unclear, the owner's)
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
    if len(syms) > 1 and not out["detailed"]:
        out.update(kind="unclear", symbols=syms)
        return out
    out["kind"] = action or ("enter" if out["detailed"] else "unclear")
    if out["kind"] == "enter" and out.get("both_sides"):  # (1.520: "לונג" and "שורט" both his words: the owner's side)
        out.update(kind="unclear", review="גם לונג וגם שורט בהודעה: הכיוון שלך")
    elif out["kind"] == "enter" and not out["side_said"] and SIDE_OTHER.search(t):
        # (1.520, the chaos review: "השורט שלי בזהב, מוסיף" / "עוברים להשורט": a side word not his own form is never a
        #  default long)
        out.update(kind="unclear", review="הכיוון לא ברור מההודעה: הכיוון שלך")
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
    if p.get("no_symbol"):
        nums = [f"סיכון {p['risk_pct']:g}%" if p.get("risk_pct") else "", _his_stop_words(p),
                f"יעד {p['tp'] or p['tp_pts']:g}" if p.get("tp") or p.get("tp_pts") else ""]
        return f"כניסה בלי סימבול ({' · '.join(x for x in nums if x) or 'בלי מספרים'}): {NO_SYMBOL}"
    if p["kind"] == "unclear":
        return f"{', '.join(p.get('symbols') or [sym])}: {p.get('review') or 'לא ברור מה לעשות'} (ממתין להחלטה שלך)"
    said = f" (הסימבול מההודעה הקודמת שלו: {PROXY_NAMES.get(p['assumed'], p['assumed'])})" if p.get("assumed") else ""
    if p["kind"] == "cancel":
        side = (" השורט" if p["side"] == "short" else " הלונג") if p.get("side_said") else ""
        return f"ביטול{side} ב-{sym}: מה שעוד לא נשלח מבוטל (פוזיציה שכבר נכנסה לא נסגרת לבד){said}"
    if p["kind"] == "exit" and p.get("last"):
        return f"סגירת העסקה האחרונה שלו ב-{sym} בלבד{when}{said}"
    if p["kind"] == "exit" and p.get("first"):
        return f"סגירת {'העסקה הראשונה' if p['first'] == 1 else str(p['first']) + ' העסקאות הראשונות'} שלו ב-{sym}{when}{said}"
    if p["kind"] == "stop":
        mv = p.get("move") or {}
        far = "לכניסה שלו" if not mv.get("pts") else f"{mv['pts']:g} נקודות {'מעל ' if mv.get('dir') == 'above' else 'מתחת ל' if mv.get('dir') == 'below' else 'מ'}הכניסה שלו"
        which = mv.get("which")
        whose = ("בעסקה האחרונה שלו" if which == "last" else f"ב-{which[1]} העסקאות הראשונות שלו" if isinstance(which, (list, tuple))
                 else "בכל העסקאות הפתוחות שלו")
        return f"הזזת הסטופ ב-{sym}: {far}, {whose}{said}"
    if p["kind"] == "exit":
        return f"יציאה מלאה מ-{sym}{when}{said}"
    if p["kind"] == "reduce" and p.get("part"):
        part = {0.5: "חצי", 0.25: "רבע"}.get(p["part"]) or ("שליש" if abs(p["part"] - 1 / 3) < 1e-6 else "שני שליש" if abs(p["part"] - 2 / 3) < 1e-6 else f"{p['part']:.0%}")
        return f"סגירה של {part} מ-{sym}{when}{said}"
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
    MAX_LOTS = 3  # (1.510) his lots open in one instrument at most; more waits for the owner
    # (1.512, the owner, 04.12.2026: no cap on his new lots a day: MAX_LOTS_DAY is gone)
    RATIO_EVERY = 1800  # (1.512) seconds between two measures of an underlying's ratio to its live fund (UNDER_LIVE)
    GO_RETRY = 300  # (1.512) seconds an entry to go now is tried again when it has no price yet (was: an error at once)
    WAIT = 3600  # seconds a signal waits for the owner's yes (then it's stale: the price has moved)
    TRIGGER_DAYS = 3  # a "מעל 240 אכנס" stays armed this many days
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
    HIS_PCT = (0.3, 25.0)  # (1.520) his stop's distance the trailing stop takes alone; outside it waits for the owner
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
            last = next((m for m in reversed(st["msgs"]) if m.get("symbol") and now - m["ts"] <= self.CONTEXT), None)
            p = parse(text, last and last["symbol"])
            # (a proxy's message is remembered by its underlying: his next line's price is bitcoin's, not BITX's)
            msg = {"id": msg_id, "h": h, "ts": now, "author": author, "text": text[:2000], "source": source, "kind": p["kind"],
                   "symbol": p.get("underlying") or p.get("symbol")}
            st["msgs"].append(msg)
            sig = {**p, "id": msg_id, "ts": now, "text": text[:600], "what": describe(p), "status": "info", "why": None,
                   "author": author}
            if author and who and who.lower() not in author.lower() and source == "inbox":
                sig.update(status="ignored", why=f"לא של {who}")
            elif p["kind"] == "info":
                pass
            elif p.get("no_symbol"):  # (never by itself, whatever the settings: it waits for his correction, or the owner)
                sig.update(status="waiting", why=NO_SYMBOL)
            elif p["asset"] == "future" or (p["side"] == "short" and p["asset"] != "proxy"):
                sig.update(status="unsupported", why="שורט במניות / חוזה בלי קרן: עוד לא נכנסים אוטומטית (זהב, כסף, ביטקוין, "
                           "אתריום, נאסד\"ק, S&P, דאו, ראסל ונפט כן, דרך ה-ETF)")
            elif p["kind"] == "cancel":  # (1.510: whatever the settings; it only ever takes off)
                sig.update(self._cancel(st, sig, now, S))
            elif p.get("last") and self._last_lot(st, sig, now):
                pass  # (his last trade not sent yet: cancelled here; or never ours: nothing to close. Said in sig)
            elif not S.get("mentor_on", True):
                sig.update(status="off", why="המסחר לפי המנטור כבוי בהגדרות")
            elif p.get("underlying") == "OIL" and (p.get("stop_pts") or p.get("tp_pts") or (p.get("move") or {}).get("pts")):
                # (1.522, the chaos review: oil's "points": dollars or cents? the owner's)
                sig.update(status="waiting", why="נקודות בנפט: לא ברור אם בדולרים או בסנטים, ממתין להחלטה שלך")
            elif p["kind"] == "stop" and S.get("mentor_auto", True) and self.clear_move(p, text):
                # (1.522, the owner, 06.12.2026: "fix or raise the stop when he writes it", automatic, at IBKR too: his
                #  entry ("STOPים לכניסה") or points with their side said ("20 נקודות מעל מחיר הכניסה"))
                sig.update(status="running", why="הזזת סטופ: אוטומטית", started=now, auto_move=True)
            elif p["kind"] == "stop":  # (1.512: his stop moved: the owner's yes in the mail, the level worked out for each trade)
                sig.update(status="waiting", why="הזזת סטופ: ממתין להחלטה שלך")
            elif p["kind"] == "unclear" or not S.get("mentor_auto", True):
                sig.update(status="waiting", why=None if p["kind"] != "unclear" else p.get("review") or "לא ברור מה לעשות")
            elif p["kind"] == "enter" and p.get("review"):
                # (1.512, the owner, 04.12.2026: "the messages that aren't his full template: automatic". What still waits is
                #  a message that may be misread: a question mark, a negation before the side, a stop's words, cut off,
                #  a risk out of range)
                sig.update(status="waiting", why=p["review"])
            elif p["trigger"]:
                sig.update(status="armed")
            elif self.session(now) == "closed":
                sig.update(status="queued", why=self.QUEUED)
            else:
                sig.update(status="go")
            if sig.get("symbol") and sig["status"] not in ("info", "ignored", "unsupported"):
                sig["ref"] = self._ref_now(sig, now)
            if sig.get("symbol") and p["kind"] == "enter" and sig["status"] != "ignored":
                self._supersede(st, sig, now)
            st["signals"][msg_id] = sig
            self._save(st)
        if sig["status"] != "ignored":  # (a mail of it, by Atlas' mail settings: the owner, 02.11.2026)
            try:
                with self.a.mentor_mail_lock:
                    q = self.a._get("mentor_mails", []) or []
                    q.append({"ts": now, "text": text[:2000], "author": author, "symbol": sig.get("symbol"),
                              "status": sig["status"], "what": sig.get("what"), "why": sig.get("why"), "id": msg_id,
                              # (1.512, the owner: "every mail that needs my decision: approve / decline buttons in it")
                              "choices": self.choices(sig) if sig["status"] == "waiting" else None})
                    self.a._set("mentor_mails", q[-50:])
            except Exception as e:
                log.warning("mentor mail queue: %s", e)
        if sig["status"] not in ("info", "ignored"):
            self.a.note("mentor", f"🎓 המנטור: {sig.get('symbol') or ''}", f"{sig['what']}" + (f" · {sig['why']}" if sig.get("why") else ""), now=now)
        if sig["status"] == "go" and run:
            threading.Thread(target=self.execute, args=(msg_id,), daemon=True, name="mentor-go").start()
        if sig.get("auto_move") and sig["status"] == "running":
            signals = dict(self._state()["signals"])
            if run:
                threading.Thread(target=self._run_move, args=(msg_id, sig, signals, None, now), daemon=True,
                                 name="mentor-stop").start()
        # (1.517, the owner's yes 06.12.2026: a video he links is kept for the tab's "his plan" card, INFORMATION only:
        #  after the order's thread is on its way, in memory (its own thread stores it); nothing of it ever comes back
        #  into a message's reading or any order)
        if sig["status"] != "ignored" and getattr(self.a, "videos", None) is not None:
            try:
                self.a.videos.queue(text, now, msg_id)
            except Exception as e:
                log.warning("mentor videos queue: %s", e)
        return sig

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

    def _hm(self, ts):
        return dt.datetime.fromtimestamp(ts, a_ny()).strftime("%H:%M")

    def _cancel(self, st, sig, now, S):
        """His cancel (1.510; 04.12.2026, "זהב ביטול שורט" five minutes after the short, while it waited for the
        pre-market, and the short went at 04:00 all the same): his entries in the symbol (of the side he names) not sent
        yet, cancelled now, so the queue never sends them. An entry of ours at IBKR not filled yet: cancelled there
        (execute, "go"). A position already in is never closed by itself on a cancel: it waits for the owner's yes
        (then an exit). The signal's status and why."""
        n = 0
        for s in st["signals"].values():
            if (s.get("kind") == "enter" and s.get("symbol") == sig["symbol"] and s["status"] in UNSENT and s["id"] != sig["id"]
                    and s["ts"] <= now and (not sig.get("side_said") or s.get("side") == sig["side"])):
                s.update(status="cancelled", why=f"בוטל בהודעה שלו ({self._hm(now)} ניו יורק)", cancelled_by=sig["id"])
                n += 1
        sig["unsent"] = n
        mine = self._side(self._orders(self.a._get("ibkr", {"orders": {}}), sig["symbol"], S.get("ibkr_mode", "paper")), sig)
        said = f"בוטלו {n} איתותים שלו שעוד לא נשלחו" if n else ""
        if any(o["status"] == "sent" for o in mine):  # (at IBKR, not filled yet: cancelled there now)
            return {"status": "go", "why": said or None}
        if mine:
            return {"status": "waiting", "why": (said + ". " if said else "") + self._held_why(mine)}
        return {"status": "done", "why": said} if n else {"status": "skipped", "why": "אין מה לבטל: אין איתות שלו שממתין ואין פוזיציה"}

    @staticmethod
    def _side(recs, sig):
        return [o for o in recs if not sig.get("side_said") or (o.get("side") or "long") == sig["side"]]

    @staticmethod
    def _held_why(held):
        n = sum(o.get("filled") or 0 for o in held if o["status"] == "open")
        return (f"ביטול אחרי שכבר נכנסנו ({n:g} מניות): הפוזיציה לא נסגרת לבד. 'בצע' = לסגור אותה")

    def _last_lot(self, st, sig, now):
        """His "close the last trade" (1.510): the last entry of his in the symbol is the lot (each entry is a record of its
        own at IBKR, its own bracket). Not sent yet: cancelled here, nothing to send (True). Never ours (skipped, refused,
        declined...): nothing to close (True). Sent: sig["lot"] names it, and the exit closes that record only (False)."""
        his = [s for s in st["signals"].values() if s.get("kind") == "enter" and s.get("symbol") == sig["symbol"]
               and s["id"] != sig["id"] and s["ts"] <= now and s["status"] not in ("cancelled", "superseded", "ignored", "info")]
        # (1.512, the chaos review: his "close the last trade" again is the one before it: a lot already closed (no record of
        #  it left at IBKR) or that another close of his is on its way to, is not his last trade any more)
        st_ib = self.a._get("ibkr", {"orders": {}})
        alive = {o.get("signal") for o in st_ib["orders"].values() if o.get("strategy") == "mentor"
                 and o["status"] in ("sent", "open") and not o.get("exit_sent")}
        taken = {x.get("lot") for x in st["signals"].values() if x.get("lot") and x["id"] != sig["id"]
                 and x["status"] in ("go", "queued", "armed", "waiting", "running")}
        his = [s for s in his if not (s["status"] == "done" and s["id"] not in alive) and s["id"] not in taken]
        if not his:
            sig.update(status="skipped", why="לא נמצאה עסקה קודמת שלו בסימבול הזה: לא נסגר כלום")
            return True
        lot = max(his, key=lambda s: s["ts"])
        sig["lot"] = lot["id"]
        if lot["status"] in UNSENT:
            lot.update(status="cancelled", why=f"נסגרה בהודעה שלו לפני שנשלחה ({self._hm(now)} ניו יורק)", cancelled_by=sig["id"])
            sig.update(status="done", why=f"העסקה האחרונה שלו ({self._hm(lot['ts'])}) עוד לא נשלחה: בוטלה")
            return True
        if lot["status"] not in ("done", "running"):
            sig.update(status="skipped", why=f"העסקה האחרונה שלו ({self._hm(lot['ts'])}) לא בוצעה אצלנו: אין מה לסגור")
            return True
        return False

    def _supersede(self, st, sig, now):
        """His correction (1.496): an entry of his without a symbol, still waiting, from the last CONTEXT seconds, with
        the same numbers as this one (every number either gives, the same): marked superseded by it, so the owner never
        approves both."""
        for s in st["signals"].values():
            if not (s.get("no_symbol") and s["status"] == "waiting" and 0 <= now - s["ts"] <= self.CONTEXT and s["id"] != sig["id"]):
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
        self.a.note("mentor", f"{'✅' if sig['status'] == 'done' else '⏭️'} המנטור · {sig.get('symbol')}",
                    f"{sig['what']}" + (f" · {sig['why']}" if sig.get("why") else ""), now=now)
        return sig

    def _move_stops(self, signals, sig, choice, now):
        """His stop moved (1.512), by the owner's yes: for each of his trades it names, open at IBKR, the level from his
        entry (the underlying's price at his message; else ours at our entry) by his points, mapped to the fund as the
        entry's stop was (the fund's price and the underlying's then, the beta), kept on the record ("his_stop"); the
        watchdog (guard) takes the trade out when the price passes it. (1.522, the owner, 06.12.2026: IBKR's trailing stop
        moves there too, still trailing, at the new distance; only ever closer: a trailing stop already past his new level
        (above it in a long, below in a short) stays where it is. A level past the price now is the watchdog's.)"""
        mv = sig.get("move") or {}
        S = self.a.settings()
        mode = S.get("ibkr_mode", "paper")
        auto = bool(sig.get("auto_move"))
        with self.a.ib_lock:
            st_ib = self.a._get("ibkr", {"orders": {}})
            q = self.a.quotes.get(sig["symbol"])
            price = q["price"] if q and now - q.get("ts", 0) <= 120 else None
            recs = sorted([o for o in self._orders(st_ib, sig["symbol"], mode) if o["status"] == "open" and (o.get("filled") or 0) > 0],
                          key=lambda o: o.get("sent") or 0)
            which = mv.get("which")
            if which == "last" or isinstance(which, (list, tuple)):
                # (1.522, the chaos review: "his first two" are HIS trades, by his messages, not ours: one of his we
                #  skipped would move his third. Ours of his named ones; one of them not ours: by itself, it waits)
                exits = [x["ts"] for x in signals.values() if x.get("symbol") == sig["symbol"] and x.get("kind") == "exit"
                         and x["ts"] < sig["ts"]]
                his = sorted([x for x in signals.values() if x.get("symbol") == sig["symbol"] and x.get("kind") == "enter"
                              and x["ts"] < sig["ts"] and x["ts"] > max(exits, default=0)], key=lambda x: x["ts"])
                named = his[-1:] if which == "last" else his[:int(which[1])]
                ids = {x["id"] for x in named}
                ours = {o.get("signal") for o in recs}
                if auto and (not named or not ids <= ours):
                    return {"status": "waiting", "why": "הזזת סטופ לעסקאות מסוימות שלו, ולא כולן אצלנו: ממתין להחלטה שלך"}
                recs = [o for o in recs if o.get("signal") in ids]
            if not recs:
                return {"status": "skipped", "why": f"אין לנו עסקאות פתוחות שלו ב-{sig['symbol']}"}
            plan = []
            for o in recs:
                k = -1 if o.get("side") == "short" else 1
                px = o.get("proxy") or {}
                his = signals.get(o.get("signal")) or {}
                # (his entry: his trigger's level when it waited for one, else the price at his message; ours when neither)
                trig = (his.get("trigger") or {}).get("price")
                base_u = (trig or (his.get("ref") or {}).get("under") or px.get("under")) if px else (trig or o.get("entry") or o.get("ref"))
                if not base_u:
                    continue
                pts = float(mv.get("pts") or 0)
                d = mv.get("dir")
                sgn = (1 if d == "above" else -1 if d == "below" else k if choice == "toward" else -k if choice == "away" else 0)
                level_u = base_u + sgn * pts
                if level_u <= 0:
                    continue
                level = ((o["entry"] * math.exp((px.get("beta") or 1.0) * math.log(level_u / px["under"]))
                          if px.get("under") and o.get("entry") else None) if px else level_u)
                if auto and (not price or not level or (price - level) * k <= price * 0.001):
                    # (1.522, the chaos review: by itself, a level already past the price (a misread, oil's cents) never
                    #  sells: the owner's)
                    return {"status": "waiting", "why": "הרמה החדשה כבר מעבר למחיר עכשיו (או שאין מחיר): ממתין להחלטה שלך"}
                plan.append((o, k, px, level_u, level))
            moved, gw = [], None
            try:
                for o, k, px, level_u, level in plan:
                    if px:  # (his level is the underlying's: kept in it; in the fund's price only when it can be mapped)
                        px["stop"] = round(level_u, 2)
                    o.update(his_stop=_tick(level) if level else None, his_moved=now, his_moved_by=sig["id"])
                    ib = self._move_ibkr(o, level and _tick(level), price, k, now, lambda: gw or self.a._gateway())
                    if ib.get("gw"):
                        gw = ib["gw"]
                    moved.append(f"{o.get('filled'):g} ב-" + (f"{_tick(level):,.2f}" if level else "?")
                                 + (f" ({level_u:,.2f})" if px else "") + f" ({ib['said']})")
            finally:
                self.a._set("ibkr", st_ib)
        if not moved:
            return {"status": "skipped", "why": "אין מחיר כניסה שלו לחשב ממנו את הסטופ"}
        return {"status": "done", "why": "הסטופ שלו הוזז: " + "; ".join(moved), "moved": len(moved)}

    def _move_ibkr(self, o, level, price, k, now, gateway):
        """(1.522) IBKR's trailing stop of a trade to his new level, only when it is closer than where IBKR's may be now
        (the record's stop isn't IBKR's live one: ib_async doesn't refresh a trail's stop; where it may be is worked out
        from the best price seen since the entry, at its percent), and on the right side of the price now. It trails on
        from there at its own percent (his first distance: never a 0.4% trail for the rest of the trade)."""
        stop_id = (o.get("ids") or {}).get("stop")
        if not (level and stop_id):
            return {"said": "באינטראקטיב: אין סטופ להזיז"}
        if not price:
            return {"said": "באינטראקטיב: אין מחיר עכשיו, השומר שומר על הרמה"}
        if (price - level) * k <= price * 0.001:
            return {"said": "המחיר כבר עבר אותה: השומר יוצא"}
        tp = float(o.get("trail_pct") or self.trail_pct())
        seen = [x for x in (self.best.get(o["key"]), price, o.get("entry")) if x]
        best = max(seen) if k > 0 else min(seen)
        trailed = best * (1 - k * tp / 100)
        may = trailed if not o.get("stop") or (trailed - o["stop"]) * k > 0 else o["stop"]
        if (level - may) * k <= price * 0.001:
            return {"said": f"הנגרר כבר ב-{may:,.2f} בערך: נשאר"}
        try:
            gw = gateway()
            mod = getattr(gw, "modify_checked", None) or gw.modify
            ok = mod(stop_id, trailingPercent=tp, trailStopPrice=level)
        except Exception as e:
            self.a.ibkr_alert("הזזת הסטופ של המנטור", f"{type(e).__name__}: {e}", o["symbol"], now)
            return {"said": f"אינטראקטיב: {type(e).__name__}"}
        if not ok:
            return {"gw": gw, "said": "אינטראקטיב לא אישר: השומר שומר על הרמה"}
        o.update(stop=level, stop_moved=now)
        return {"gw": gw, "said": f"נגרר מ-{level:,.2f}, {tp:g}%"}

    def _ref_now(self, sig, now):
        """The prices known in memory now (no I/O): the underlying's (a stock's own) and the ETF's / the stock's."""
        q = self.a.quotes.get(sig["symbol"])
        etf = q["price"] if q and now - q.get("ts", 0) <= 300 else None
        if sig.get("asset") == "proxy":
            u = self.uq.get(sig.get("under_symbol"))
            under = self._under_live(sig.get("under_symbol"), now) or (  # (1.512: the live fund's, the second's)
                u["price"] if u and now - u["read"] <= 120 and now - u["ts"] <= self.UNDER_STALE else None)
        else:
            under = etf
        return {"under": under, "etf": etf, "ts": now}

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
        return live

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
        return self.ratio.get(ysym)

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
        return q["price"]

    def beta(self, etf, now, fetch=True):
        """The ETF's beta to its underlying: the slope of their daily log returns over BETA_DAYS trading days, measured
        once a New York day (kept within BETA_BOUNDS); the fund's own multiple when it can't be measured (tried again
        within the hour). {"beta", "raw", "n", "day", "source": "ols" / "fallback"}. fetch False: what is kept, never
        read now (under the IBKR lock)."""
        B = self.a._get("mentor_beta", {}) or {}
        b = B.get(etf)
        day = dt.datetime.fromtimestamp(now, a_ny()).date().isoformat()
        under, fallback = next((y, f) for e, y, f in PROXIES.values() if e == etf)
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
            was = sig["status"]
            S = self.a.settings()
            # (1.510, the chaos review: the queue and the armed honour the settings as they are now: off sends nothing,
            #  "באישור שלי" makes one the owner didn't approve wait for him. A cancel only ever takes off: it goes)
            if was in ("queued", "armed") and sig["kind"] != "cancel":
                if not S.get("mentor_on", True):
                    sig.update(status="off", why="המסחר לפי המנטור כבוי בהגדרות", done=now)
                    self._save(st)
                    return sig
                if not S.get("mentor_auto", True) and not sig.get("decided"):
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
                if sig["kind"] == "enter":
                    out = self._enter(gw, st_ib, sig, mine, have, mode, now, sess, was)
                else:
                    if sig.get("lot"):  # (1.510: his last trade only: its own record)
                        mine = [o for o in mine if o.get("signal") == sig["lot"]]
                        if not mine:
                            return {"status": "skipped", "why": "העסקה האחרונה שלו כבר לא פתוחה אצלנו"}
                        have = sum(o.get("units") or 0 for o in mine)
                    elif sig.get("first"):  # (1.512: his first trade(s): our oldest lots in it)
                        lots = sorted({o.get("signal") for o in mine}, key=lambda i: min(x.get("sent") or 0 for x in mine if x.get("signal") == i))
                        keep_ids = set(lots[:int(sig["first"])])
                        mine = [o for o in mine if o.get("signal") in keep_ids]
                        have = sum(o.get("units") or 0 for o in mine)
                    if not mine:
                        return {"status": "skipped", "why": f"אין לנו פוזיציה של המנטור ב-{sym}"}
                    keep = (0.0 if sig["kind"] == "exit" else have * (1 - sig["part"]) if sig.get("part")
                            else sig["size"] if sig.get("size") is not None else have / 2)
                    if keep >= have - 1e-9:
                        return {"status": "skipped", "why": "כבר בכמות הזאת או פחות"}
                    out = self._sell(gw, st_ib, mine, 1 - keep / have, now, sig, sess)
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
        if held:
            return {"status": "waiting", "why": (why + ". " if why else "") + self._held_why(held), "cancelled": n}
        return {"status": "done" if n or sig.get("unsent") else "skipped", "why": why or "אין מה לבטל", "cancelled": n}

    def _enter(self, gw, st_ib, sig, mine, have, mode, now, sess, was="go"):
        from .ibkr import trail_offset
        a, S, sym = self.a, self.a.settings(), sig["symbol"]
        short = sig.get("side") == "short"
        k = -1 if short else 1
        if any((o.get("side") == "short") != short for o in mine):
            return {"status": "skipped", "why": f"יש לנו {'לונג' if short else 'שורט'} של המנטור ב-{sym}: קודם יוצאים ממנו"}
        try:  # (the account's positions now, from IBKR, not the page's last reading: 1.496)
            held = gw.positions() or {}
        except Exception as e:
            raise NoGateway(f"קריאת הפוזיציות: {type(e).__name__}: {e}")
        pos = (held.get(sym) or (0.0,))[0]
        if pos * k < 0:  # (a sale against a long held closes it, never opens a short; and a buy, a short's)
            return {"status": "skipped", "why": f"בחשבון יש {sym} בכיוון ההפוך ({pos:g} מניות): הוראה בכיוון הזה הייתה סוגרת אותה"}
        if sig.get("add"):  # (1.510: "הוספה", "מוסיף", "מחזיר": a lot of its own beside the ones held, within the caps)
            add = min(self.MAX_UNITS, sig["size"] if sig.get("size") is not None else 1.0)
            if not sig.get("owner_ok") and len(mine) >= self.MAX_LOTS:
                return {"status": "waiting", "why": f"הוספה: כבר {len(mine)} עסקאות פתוחות שלו ב-{sym} (עד {self.MAX_LOTS} לבד): ממתין לאישור שלך"}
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
            base = T["price"] if was == "armed" and T else (sig.get("ref") or {}).get("under")
            if not (now_u and base):  # (never skipped silently: no price to check against waits the retry hour, then goes)
                if now - (sig.get("retry_from") or now) < self.RETRY_FOR:
                    raise NoPrice("אין עדיין מחיר מההודעה (או מעכשיו) לבדיקת התזוזה")
                return {"status": "skipped", "why": "אין מחיר מההודעה: אי אפשר לבדוק כמה המחיר זז מאז, לא נכנסים"}
            # (1.510, the chaos review: his target reached since, or a run in his favour of more than his own stop's
            #  distance (1R), and it's late; with no stop of his, MOVED either way as before)
            if lv["tp_under"] and (lv["tp_under"] - now_u) * k <= 0:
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
            if not lo <= pct <= self.HIS_PCT[1] and not sig.get("owner_ok"):
                return {"status": "waiting", "why": f"הסטופ שלו במרחק {pct:g}% מהמחיר ({his:,.2f} מול {price:,.2f}), מחוץ "
                        f"ל-{lo:g}-{self.HIS_PCT[1]:g}%: ממתין לאישור שלך"}
            pct = min(max(pct, self.HIS_PCT[0]), self.HIS_PCT[1])
        per = price * max(pct, base_pct) / 100  # (what a share may lose, for the size)
        # (1.522, the owner, 06.12.2026: "the trade's size is always $6,000": mentor_size a full one, his "חצי" half of it,
        #  his risk's percent no longer sizes it)
        size = float(S.get("mentor_size") or 6000.0)
        qty = int(size * add // price)
        cap = float(S.get("mentor_max_risk_pct") or 10.0)
        if sig.get("add") and not sig.get("owner_ok") and qty >= 1:  # (his lots in it together, at the trailing stop's distance)
            worth = (a.status.get("ibkr_acct") or {}).get("net_liq") or 0
            held = sum((o.get("filled") or o.get("qty") or 0) * (o.get("entry") or o.get("ref") or price) * max(o.get("trail_pct") or base_pct, base_pct) / 100 for o in mine)
            if not worth or held + qty * per > worth * cap / 100 + 1e-6:
                return {"status": "waiting", "why": f"הוספה: הסיכון שלו ב-{sym} יחד (${held + qty * per:,.0f}) מעל {cap:g}% מהתיק: ממתין לאישור שלך"}
        if qty < 1:
            return {"status": "skipped", "why": f"פחות ממניה אחת: מניה עולה ${price:,.2f}, הסכום לטרייד ${size * add:,.0f}"}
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
                                "his_stop": lv["his_stop"], "ib_status": answer.get("status"),
                                "proxy": {"of": sig["underlying"], "symbol": sig["under_symbol"], "under": lv["under"],
                                          "beta": lv["beta"], "beta_source": lv["beta_source"], "tp": lv["tp_under"],
                                          "stop": lv["his_under"]} if sig.get("asset") == "proxy" else None}
        log.warning("Mentor: %s %s %d shares (%s), trailing %.1f%% from %.2f%s", act, sym, qty, sess, pct, stop,
                    f", target {lv['tp']:.2f}" if lv["tp"] else "")
        return {"order": key, "qty": qty, "side": "short" if short else "long", "price": round(price, 2), "stop": stop,
                "trail_pct": pct, "target": lv["tp"], "his_stop": lv["his_stop"], "limit": limit, "under": lv["under"],
                "beta": lv["beta"], "at": "now" if sess == "open" else sess, "add": bool(sig.get("add"))}

    def _sell(self, gw, st_ib, mine, part, now, sig, sess="open", market=False):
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
        if left < 1 and not cancelled:
            return {"status": "skipped", "why": "פחות ממניה אחת למכור" if not held or total > 0 else "אין מניות שלו בחשבון (הסטופ כבר יצא?)"}
        # (in the regular session at the market, its stop and target then taken off or made smaller: 1.512's limit in the
        #  OCA group there was undone by the chaos review: one not filled in a fast move was cancelled, his exit lost)
        q = self._quote(gw, sig["symbol"], now, sess) if held and left > 0 and sess != "open" else None
        for o in sorted(held, key=lambda x: -x["sent"]):
            if left <= 0:
                break
            take = min(o["filled"], left)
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
                                      "ids": {"parent": None, "exit": sid}, "exit_sent": now, "exit_why": "mentor",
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
            return q["price"] if q and now - q["read"] <= 60 and now - q["ts"] <= self.UNDER_STALE else None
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
                    got["under"] = self.fetch(s["under_symbol"])["price"] if s.get("asset") == "proxy" else got["etf"]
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
        sess = self.session(now)
        sigs = [s for s in self._state()["signals"].values() if s["status"] in ("armed", "queued", "waiting", "go", "running")]
        self._fill_refs(sigs, now)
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
                and o.get("trail_pct")]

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
                if s["status"] == "waiting" and now - s.get("wait_from", s["ts"]) > self.WAIT:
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
                    if s["kind"] == "enter" and now - s["ts"] > self.TRIGGER_DAYS * 86400:
                        s.update(status="expired", why=f"המחיר לא הגיע תוך {self.TRIGGER_DAYS} ימים")
                        changed = True
                        continue
                    price = self._trigger_price(s, now) if live and now >= s.get("retry_at", 0) else None
                    if price is None:
                        continue
                    T = s["trigger"]
                    if (T["dir"] == "above" and price > T["price"]) or (T["dir"] == "below" and price < T["price"]):
                        due.append(s["id"])
            if changed:
                self._save(st)
        for s in cut:
            self.a.ibkr_alert("איתות של המנטור נקטע", f"{s.get('what')}: נשאר 'נשלח' יותר מ-{self.RUNNING_MAX // 60} דקות", s.get("symbol"), now)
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
                "videos": self._videos_view()}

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
