"""1.530, the owner's yes (item C): the multi-instrument splitter, in the SHADOW. A mentor message that parse() reads as
not understood and that names two or more instruments ("לונגים זהב נסדק החוצה") is split here into one action per
instrument, and what it WOULD do is kept beside the message (atlas_kv "mentor_multi") for the owner to label. Nothing
here ever reaches an order: the live path still mails such a message and does nothing.

All or nothing, per message: one red flag anywhere and the whole message would be mailed. The red flags (the chaos
review of the prototype, 56 cases): an exclusion ("חוץ מ", "מלבד", "בלי <instrument>"), his report of the past or what
he would do ("סגרתי", "מימשנו", "הייתי", "אתמול", "שבוע שעבר"), a condition ("אם", "במידה", "רק אם", "עד ש"), a question,
"מי שרוצה", an entry / an add / a flip, both sides, a side word that binds to no instrument right after it, a level or
a count of lots for a list, "גם" / "כנ"ל" after a reduce or a count, two actions on one instrument, an instrument named
with no words of its own, a line of a trade's words with no instrument.

The card's verdict rule (set before its data, STATUS.md 1.530): at least 20 such messages, over at least 14 days, and
0 whose WOULD the owner labelled as adding risk: then the owner is asked whether to switch it on. Never by itself."""
import re
import threading
import time

from .mentor import (ADD_W, ASK, ASSETS, BEFORE_WEEK, COND, COND_X, EXCLUDE, FLIP_W, HYPO, LATIN_ASSETS, NEG_SAID, NOT_TICKERS,
                     OPTIONAL, PAST_W, PROXY_ALIAS, SIDE_ANY_L, SIDE_ANY_S, WITHOUT, YESTERDAY, _acts, _norm, family, fuzzy_asset,
                     parse, tickers)

HB, HE = r"(?<![א-ת])", r"(?![א-ת])"
# between two instruments of one list: spaces, commas, "/", "+", "&", "-", "וגם", "גם", "וכן", "ו" (the "ו" prefix is
# inside the second mention's own span)
LIST_SEP = re.compile(r"[^0-9A-Za-zא-ת.;!?]*(?:(?:ו?גם|וכן|ו-?)[^0-9A-Za-zא-ת.;!?]*)?")  # (his emojis too: "זהב 🟡 נסדק")
# (his first person's past beyond the exits' words: "הזזתי סטופ", "העברתי", "ביטלתי", "הוספתי", "נכנסתי", "מכרתי")
PAST_MORE = re.compile(r"^[וש]?(?:הזז|העבר|הרמ|העלי|ביטל|הוספ|נכנס|קנינ|מכר|שמ|עדכנ|הצב)(?:נו|תי)$")
NEG = re.compile(HB + r"ו?(?:לא|אל)" + HE)
NEG_END = re.compile(HB + r"ו?(?:לא|אל)" + HE + r"[^0-9A-Za-zא-ת]*$")
# a clause: a line, or a sentence of it ("." / ";" / "!" not inside a number)
CLAUSE = re.compile(r"\n+|(?<!\d)[.;!]+(?!\d)|(?<=\d)[.;!]+(?=\s|$)")
SAME = re.compile(HB + r"(?:ו?גם|כנ\"?ל|אותו דבר|באותו אופן|אותו הדבר)" + HE)
NEG_BEFORE = re.compile(HB + r"ו?(?:לא|אל)\s*(?:את\s+)?$")
UNTIL = re.compile(HB + r"עד\s*ש")
LOT_WORD = re.compile(r"[וה]?(?:עסק|פוזיצי|כניס|אחרונ|ראשונ|שני|לונג|שורט)")
SIDE_GAP = re.compile(r"[\s,:\-–]*")
EXEC = ("exit", "reduce", "stop", "cancel", "tp", "move_trigger")
# (1.589, the review: an instrument's words the splitter leaves aside ("נסדק ממשיכים להחזיק") must be commentary only; a
#  number, a size, a buy / a sell there ("זהב לקנות", "זהב רבע", "ביטקוין 85000") is an order of his not read: mailed)
LOUD = re.compile(r"\d|%|אחוז|חצי|רבע|שליש|כמות|כפול|(?<![א-ת])[ושל]?(?:קנ|קונ|מכר|מוכר|למכור)|(?<![A-Za-z])(?:BUY|SELL)(?![A-Za-z])", re.I)
# (1.589, the chaos review of the live split: 146 messages in his style, ~40 traded what he didn't mean. The parts a split
#  does must be his plain orders, nothing around them)
# "גם" / "כנ"ל" carries the last verb only when it is all the instrument's words ("נסדק גם"), never "ביטקוין גם בסדר"
SAME_ONLY = re.compile(r"(?:ו?גם(?: כן)?|כנ\"?ל|אותו דבר|באותו אופן|אותו הדבר)")
EXCLUDE_MORE = re.compile(HB + r"(?:למעט|פרט\s*ל|משאיר(?:ים)?\s+רק|נשאר(?:ים)?\s+רק)")
# each part must have one of his order's shapes...
SHAPE = re.compile(r"יש\s*ל|(?<![א-ת])[ו]?ל(?:סגור|ממש|צמצם|הפחית|חתוך|הוריד|הזיז|העביר|עדכן|בטל|קחת|קבע|צאת)(?![א-ת])|החוצה"
                   r"|(?<![א-ת])[וה]?(?:סוגרים|מממשים|ממשים|מצמצמים|מפחיתים|חותכים|מורידים|מזיזים|מעבירים|מעדכנים|מבטלים|יוצאים"
                   r"|מקבעים|לוקחים)(?![א-ת])|(?<![א-ת])(?:תסגרו|תממשו|תצמצמו|תורידו|תזיזו|תעבירו|קחו|סגרו|צאו|ממשו)(?![א-ת])"
                   r"|סטופ|STOP|ברייק", re.I)
# ...and none of what makes it not now, not an order, not his ("אסור לסגור", "נממש מחר", "אפשר לצמצם", "תזכורת:")
DENY = re.compile(HB + r"ו?(?:אין|אסור|מוקדם|אפשר|שווה|כדאי|אולי|תלוי|נשקול|תיכף|בקרוב|מחר|בהמשך|אחרי|לקראת|בפתיחה|בסגירה|ואז"
                  r"|אעדכן|נעקוב|עוקבים|חותך|נחכה|נמתין|מחכים|ממתינים|לדוגמה|דוגמה|תזכורת|סיכום|כתבתי|בתיק|קצת|חלק|יחידה"
                  r"|מעל|מתחת|נוסף|נוספת)" + HE
                  # (which of his lots: the winners / the losers, the adds, the one by a limit / a trigger, a break: mailed)
                  + r"|יש\s+מצב|כמו\s*ש|כסף|ברווח|בהפסד|הוספ|שנכנס|לימיט|טריגר|שביר|ישבור|נשבר|פריצ|פורץ")
# a number in an exit / a reduce other than its size in percent ("מ 21500", "2 עסקאות מתוך 3", "בשבירה של 3700")
NUM_LOT = re.compile(r"\d(?![\d.,]*\s*%)")
FUTURE = re.compile(HB + r"ו?נ(?:ממש|סגור|צמצם|פחית|חתוך|וריד|זיז|עביר|עדכן|בטל|יקח|קח|צא|קבע)" + HE)
PRE_OK = {"יש", "את", "כל", "everyone", "here"}
# (1.589, the chaos review's second pass: a list of words to refuse always misses his next comment ("זהב קפץ החוצה
#  מהטווח", "מזכיר למי שפספס", "כשיגיע ליעד"). So the reverse: a part done live has ONLY the words of his plain orders,
#  its instrument aside; any other word and the whole message is mailed)
PLAIN = set("""יש את ה ו ל לסגור לממש לצמצם להפחית החוצה סוגרים מממשים ממשים מצמצמים מפחיתים יוצאים
לונג לונגים הלונג הלונגים שורט שורטים השורט השורטים חצי שליש רבע שני שלישים כמות אחוז מכל מכל עסקה עסקאות
פתוחה פתוחות העסקה העסקאות אחרונה האחרונה אחרונות האחרונות ראשונה הראשונה ראשונות הראשונות שתי מהעסקה כל הכל השאר
סטופ סטופים STOP STOPים SL לכניסה להזיז להעביר לעדכן לקדם לברייק ברייק איבן""".split())


def _bare(x):
    return " ".join(re.sub(r"@everyone|@here|[^א-תA-Za-z\"\s]", " ", x).split())


MIN_MSGS, MIN_DAYS = 20, 14  # (the verdict rule, set before its data)
TONIGHT = {"id": "seed-0912-2107", "ts": 1796843220.0,  # (09.12.2026 21:07 Israel: the message that started it)
           "text": "לונגים זהב נסדק החוצה. נמתין עם השאר @everyone"}


def mentions(t):
    """(start, end, unified symbol) of every instrument named in t, in order (the words tickers() reads)."""
    t = re.sub(r"(?<![א-ת])ו?ודאו(?![א-ת])", lambda m: " " * len(m.group(0)), t)
    out = []
    for word, sym in ASSETS.items():
        for m in re.finditer(HB + r"[ובהלמשכ]{0,3}" + re.escape(word) + HE, t):
            out.append((m.start(), m.end(), sym))
    # (1.589: the names tickers() reads since 1.588 too, "BITCOIN" and a long name one letter off ("ביטקןין"): the splitter
    #  sees every instrument parse() sees, never one less)
    for m in re.finditer(r"(?<![A-Za-z])(BITCOIN|ETHEREUM)(?![A-Za-z])", t, re.I):
        out.append((m.start(), m.end(), LATIN_ASSETS[m.group(1).upper()]))
    for m in re.finditer(r"[א-ת'\"]+", t):
        sym = fuzzy_asset(m.group(0))
        if sym:
            out.append((m.start(), m.end(), sym))
    for m in re.finditer(r"(?m)^\s*(כסף)(?=\s+[ול]?(?:לונג|שורט)(?![א-ת]))", t):
        out.append((m.start(1), m.end(1), "SILVER"))
    for m in re.finditer(r"(?<![A-Za-z0-9])(M2K|US30|US100|US500|US2000|NAS100|SPX500|SP500)(?![A-Za-z0-9])", t, re.I):
        out.append((m.start(), m.end(), m.group(1).upper()))
    for m in re.finditer(r"(?<![A-Za-z])S\s?&\s?P(?![A-Za-z])", t, re.I):
        out.append((m.start(), m.end(), "SPX"))
    for m in re.finditer(r"(?<![A-Za-z0-9$&])\$?([A-Za-z]{1,5})(?![A-Za-z0-9&])", t):
        w = m.group(1)
        if len(w) <= 2 and not w.isupper():
            continue
        if w.upper() in NOT_TICKERS:
            continue
        out.append((m.start(), m.end(), w.upper()))
    out.sort(key=lambda x: (x[0], -(x[1] - x[0])))
    res, end = [], -1
    for s, e, sym in out:  # (overlaps: the longest, "דאו ג'ונס" over "דאו")
        if s >= end:
            res.append((s, e, PROXY_ALIAS.get(sym, sym)))
            end = e
    return res


def _clauses(t):
    out, at = [], 0
    for m in CLAUSE.finditer(t):
        out.append(t[at:m.start()])
        at = m.end()
    out.append(t[at:])
    return [c for c in out if c.strip()]


def _runs(c, ms):
    """The instruments of a text grouped into lists: [[(s, e, sym), ...], ...]."""
    runs = []
    for x in ms:
        if runs and LIST_SEP.fullmatch(c[runs[-1][-1][1]:x[0]]):
            runs[-1].append(x)
        else:
            runs.append([x])
    return runs


def _flags(t):
    """The message's red flags: [why]. Any one: the whole message would be mailed."""
    f = []
    if EXCLUDE.search(t) or EXCLUDE_MORE.search(t) or any(tickers(w.group(1)) or LOT_WORD.match(w.group(1)) for w in WITHOUT.finditer(t)):
        f.append("החרגה ('חוץ מ' / 'מלבד' / 'בלי')")
    if HYPO.search(t):
        f.append("'הייתי': מה שהוא היה עושה")
    if any(PAST_W.match(w) or PAST_MORE.match(w) for w in re.findall(r"[א-ת]+", t)):
        f.append("דיווח שלו בעבר ('סגרתי' / 'מימשנו')")
    if YESTERDAY.search(t) or BEFORE_WEEK.search(t):
        f.append("אתמול / שבוע שעבר")
    if COND.search(t) or COND_X.search(t) or UNTIL.search(t):
        f.append("תנאי")
    if ASK.search(t):
        f.append("שאלה")
    if OPTIONAL.search(t):
        f.append("'מי שרוצה'")
    if ADD_W.search(t) or FLIP_W.search(t) or re.search(HB + r"[וש]?(?:נכנסים|נכנס|להיכנס|ניכנס|כניסה)" + HE, t):
        f.append("כניסה / הוספה / היפוך")
    no = NEG_SAID.sub(" ", t)
    if SIDE_ANY_S.search(no) and SIDE_ANY_L.search(no):
        f.append("שני הכיוונים")
    return f


def _bound_sides(t):
    """{mention start: side} for the instruments a side word binds to: only the list right after it. (None, why) when a
    side word binds to nothing."""
    no = NEG_SAID.sub(lambda m: " " * len(m.group(0)), t)
    ms = mentions(t)
    runs = _runs(t, ms)
    starts = {r[0][0]: r for r in runs}
    out = {}
    for rx, side in ((SIDE_ANY_S, "short"), (SIDE_ANY_L, "long")):
        for m in rx.finditer(no):
            g = SIDE_GAP.match(t, m.end())
            run = starts.get(g.end())
            if not run:
                return None, "מילת כיוון שלא צמודה לנכס שאחריה"
            for x in run:
                out[x[0]] = side
    return out, None


def split(t):
    """[(symbol, sub-text, listed, start)] for each instrument he acts on, and [why] what stays not understood."""
    parts, odd = [], []
    pending = None  # (instruments named on a clause with no trade word: the next clause's words, if it names none)
    last = None
    base = 0
    for c in _clauses(t):
        off = t.find(c, base)
        base = off + len(c)
        ms = mentions(c)
        if not ms:
            if pending and _acts(c):
                parts.extend((sym, sub + " " + c, len(pending) > 1, at) for sym, sub, at in pending)
                last = (None, c, None)
            elif _acts(c) and parse(c)["kind"] != "info":
                odd.append("שורה עם מילות פעולה בלי נכס")
            pending = None
            continue
        if pending:
            odd.append("נכס בלי מילים משלו")
        pending = None
        if any(NEG_BEFORE.search(c[:x[0]]) for x in ms) or NEG_END.search(c):  # ("ולא נסדק", "...החוצה לא": mailed)
            odd.append("שלילה ליד נכס")
            continue
        runs = _runs(c, ms)
        prefix = c[:runs[0][0][0]]
        if len(runs) > 1 and _acts(prefix) and not re.fullmatch(r"[\sולבמהש]*(?:לונג|שורט)(?:ים)?[\s,:]*", prefix):
            odd.append("פועל לפני כמה נכסים שאינם רשימה אחת")
            continue
        for k, run in enumerate(runs):
            nxt = runs[k + 1][0][0] if k + 1 < len(runs) else len(c)
            tail = c[run[-1][1]:nxt]
            for s, e, sym in run:
                sub = prefix + " " + c[s:e] + " " + tail
                if k == 0 and _acts(prefix) and not _acts(tail) and tail.strip(" ,:-–"):
                    odd.append("פועל לפני הרשימה ומילים אחריה")
                    break
                if _acts(tail) or (k == 0 and _acts(prefix)):
                    parts.append((sym, sub, len(run) > 1, off + s))
                    last = (prefix, tail, sub)
                elif SAME.search(tail) and not SAME_ONLY.fullmatch(_bare(tail)):
                    odd.append(f"{sym}: 'גם' עם מילים נוספות")  # (1.589, the chaos review: "ביטקוין גם בסדר" is no exit)
                elif SAME.search(tail) and not last:
                    odd.append(f"{sym}: 'גם' בלי פעולה צמודה לפניו")  # ("זהב נשאר, ביטקוין גם": his keep, not his exit)
                elif SAME.search(tail) and last:  # ("נסדק גם": the last verb on this one, checked in would())
                    parts.append((sym, (last[0] or "") + " " + c[s:e] + " " + last[1], True, off + s))
                    parts[-1] = parts[-1] + (last[2] or last[1],)
                elif (k == len(runs) - 1 and k > 0 and not tail.strip(" ,:-–") and c[s] == "ו" and last
                      and len(run) == 1):  # ("זהב יש לסגור ונסדק": the same verb on it)
                    parts.append((sym, prefix + " " + c[s:e] + " " + last[1], True, off + s, last[2] or last[1]))
                elif k == len(runs) - 1 and not tail.strip(" ,:-–"):
                    pending = (pending or []) + [(sym, prefix + " " + c[s:e], off + s)]
                elif LOUD.search(tail) or LOUD.search(prefix):
                    odd.append(f"{sym}: מילים שלא הובנו")
                else:
                    last = None  # (1.589: an instrument left aside (his comment) breaks a "גם" after it from the verb before)
    if pending:
        odd.append("נכס בלי מילים משלו")
    return parts, odd


def is_multi(text, p=None):
    """parse() read it as not understood, and it names two instruments or more: the splitter's case."""
    p = p or parse(text)
    return p.get("kind") == "unclear" and not p.get("full") and len({x[2] for x in mentions(_norm(text))}) >= 2


def would(text):
    """What the splitter WOULD do: {"do": [{kind, sym, symbol, side, part, which, n, level}], "mail": [why]}. All or
    nothing: any "mail" and "do" is empty. Never an order."""
    t = _norm(text)
    mail = _flags(t)
    ms = mentions(t)
    if ms and any(not (w in PRE_OK or _acts(w)) for w in _bare(t[:ms[0][0]]).split()):
        mail.append("פתיחה לפני הנכס הראשון")  # (1.589, the chaos review: "תזכורת:", "סיכום יום:", "לדוגמה:")
    sides, why = _bound_sides(t)
    if why:
        mail.append(why)
    parts, odd = split(t)
    mail += odd
    do, seen = [], {}
    for x in parts:
        sym, sub, listed, at = x[:4]
        q = parse(sub)
        if q["kind"] == "info":
            if LOUD.search(sub):  # (1.589, the review: never a part of his order dropped in silence; "מחזיקים" stays aside)
                mail.append(f"{sym}: מידע עם מילים של פעולה")
            continue
        u = PROXY_ALIAS.get(q.get("underlying") or q.get("symbol"), q.get("underlying") or q.get("symbol"))
        sc = q.get("scope") or {}
        lvl = (q.get("move") or {}).get("level") or q.get("tp_to") or q.get("trigger_to") or q.get("trigger")
        side = sc.get("side") or (q.get("side") if q.get("side_said") else None)
        if q["kind"] not in EXEC or u != sym or NEG.search(sub):
            mail.append(f"{sym}: {q['kind']}")
            continue
        if lvl and listed:
            mail.append(f"{sym}: רמה אחת לכמה נכסים")
            continue
        if listed and sc.get("which") in ("count", "first", "last") and (sc.get("n") or 1) > 1:
            mail.append(f"{sym}: מספר עסקאות לכמה נכסים")
            continue
        if len(x) > 4:  # ("גם" / "כנ"ל": only an exit of all, never a reduce or a count carried over)
            if q["kind"] != "exit" or q.get("part") or sc.get("which") not in (None, "all"):
                mail.append(f"{sym}: 'גם' אחרי צמצום / מספר")
                continue
        if side != (sides or {}).get(at):
            mail.append(f"{sym}: הכיוון לא קשור לנכס הזה בלבד")
            continue
        fam = family(q.get("symbol") or sym)  # (1.589, the review: "נסדק" and "TQQQ" are one instrument, never sold twice)
        own = sub
        for a, b, _ in sorted(mentions(sub), reverse=True):
            own = own[:a] + " " + own[b:]
        if any(w not in PLAIN for w in _bare(own).split()):
            mail.append(f"{sym}: מילים מעבר להוראה שלו")
            continue
        if not SHAPE.search(sub) or DENY.search(sub) or FUTURE.search(sub):
            mail.append(f"{sym}: לא בצורה של הוראה שלו")  # (1.589, the chaos review: an order now, plainly, or mailed)
            continue
        if q["kind"] in ("exit", "reduce") and NUM_LOT.search(sub):
            mail.append(f"{sym}: מספר ביציאה")
            continue
        if q["kind"] == "reduce" and not q.get("part"):
            mail.append(f"{sym}: צמצום בלי כמות")  # (1.589, the chaos review: never half by default in a split)
            continue
        if sym in seen or fam in seen:
            mail.append(f"{sym}: שתי פעולות על אותו נכס")
            continue
        seen[sym] = seen[fam] = True
        do.append({"kind": q["kind"], "sym": sym, "symbol": q.get("symbol"), "side": side, "part": q.get("part"),
                   "which": sc.get("which"), "n": sc.get("n"), "level": (q.get("move") or {}).get("level"),
                   "sub": sub.strip()})  # (1.589: its own words, read live as a message of its own)
    if not do and not mail:
        mail.append("אין פעולה")
    if mail:
        return {"do": [], "mail": list(dict.fromkeys(mail))}
    return {"do": do, "mail": []}


def describe(w):
    """The WOULD in his words, for the card and the mail."""
    if not w or w.get("mail"):
        return "מייל בלבד: " + ", ".join((w or {}).get("mail") or [])
    k = {"exit": "סוגר", "reduce": "מצמצם", "stop": "מזיז סטופ", "cancel": "מבטל", "tp": "יעד", "move_trigger": "מזיז טריגר"}
    out = []
    for d in w["do"]:
        bits = [k.get(d["kind"], d["kind"]), d["sym"]]
        if d.get("side"):
            bits.append("לונג" if d["side"] == "long" else "שורט")
        if d.get("part"):
            bits.append(f"{round(d['part'] * 100)}%")
        if d.get("which") and d["which"] != "all":
            bits.append({"last": "אחרונה", "first": "ראשונה", "count": f"{d.get('n')} עסקאות"}.get(d["which"], d["which"]))
        if d.get("level"):
            bits.append(f"ל-{d['level']}")
        out.append(" ".join(bits))
    return " · ".join(out)


class Shadow:
    """The splitter's record (atlas_kv "mentor_multi"): each message it would split, its WOULD, and the owner's label."""

    KEY = "mentor_multi"

    def __init__(self, a):
        self.a = a
        self.lock = threading.Lock()

    def _state(self):
        st = self.a._get(self.KEY, None)
        if not isinstance(st, dict) or "rows" not in st:
            st = {"rows": []}
            w = would(TONIGHT["text"])  # (the message that started it: its first case)
            st["rows"].append({"id": TONIGHT["id"], "ts": TONIGHT["ts"], "text": TONIGHT["text"], "would": w,
                               "said": describe(w), "label": None, "seed": True})
        return st

    def observe(self, msg_id, text, now=None):
        """A message the live path read as not understood: what the splitter WOULD do, kept. Never an order."""
        if not is_multi(text):
            return None
        w = would(text)
        with self.lock:
            st = self._state()
            if any(r["id"] == msg_id for r in st["rows"]):
                return None
            row = {"id": msg_id, "ts": now or time.time(), "text": text[:2000], "would": w, "said": describe(w), "label": None}
            st["rows"] = (st["rows"] + [row])[-500:]
            self.a._set(self.KEY, st)
        return row

    def label(self, msg_id, label):
        """The owner's label of a WOULD: "right" (what he meant), "safer" (less than he meant, nothing extra), "risk" (it
        would add risk: a close / a reduce / a side he didn't mean), None to take it back."""
        if label not in (None, "right", "safer", "risk"):
            raise ValueError("תווית לא מוכרת")
        with self.lock:
            st = self._state()
            r = next((x for x in st["rows"] if x["id"] == msg_id), None)
            if not r:
                raise ValueError("אין הודעה כזו")
            r["label"] = label
            self.a._set(self.KEY, st)
        return self.view()

    def view(self, now=None):
        now = now or time.time()
        with self.lock:
            rows = list(self._state()["rows"])
        lab = [r for r in rows if r.get("label")]
        risk = sum(1 for r in lab if r["label"] == "risk")
        days = (now - min(r["ts"] for r in rows)) / 86400 if rows else 0
        go = len(rows) >= MIN_MSGS and len(lab) == len(rows) and days >= MIN_DAYS and risk == 0
        return {"rows": list(reversed(rows))[:30], "messages": len(rows), "labelled": len(lab), "risk": risk,
                "right": sum(1 for r in lab if r["label"] == "right"), "safer": sum(1 for r in lab if r["label"] == "safer"),
                "days": round(days, 1), "rule": {"messages": MIN_MSGS, "days": MIN_DAYS, "risk": 0}, "go": go}
