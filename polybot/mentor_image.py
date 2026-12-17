"""📸 A screenshot of the mentor's messages, read into their text (1.590; the owner 17.12.2026: "once there was a place to
upload a picture, the system recognises the symbols and the orders and enters by what the mentor said: bring it back, a
prominent button at the top of the trade tab's mentor").

Reading only: the picture's messages, word for word, each with its author and time as the screenshot shows them. Nothing
here is ever an order: the page shows each one with what the parser understands (the paste box's own reading), and only
the owner's click on a message sends it, as the paste box does (his answer 17.12.2026: "to show, and send by a click"), so
a misread picture never trades by itself.
"""

import base64
import binascii
import json
import os
import re

MODEL = "claude-opus-5-5"
MAX_BYTES = 8 * 1024 * 1024  # (the picture as uploaded; the page shrinks it to ~1600 px first)
TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_MESSAGES = 12

SYSTEM = ("You transcribe screenshots of a Discord trading channel (Hebrew, with tickers and numbers). Copy each message's "
          "text EXACTLY as written: every word, number, ticker, emoji and line break, the original Hebrew, nothing "
          "translated, corrected, summarised or added. Never interpret or guess a word you cannot read: write [?] in its "
          "place. Skip the app's own interface (buttons, the channel's name, reactions' counts, 'replying to' previews).")
PROMPT = ("Return ONLY a JSON array, oldest message first, one object per message: "
          '{"author": "<the name shown, or null>", "time": "<the time shown, as shown, or null>", "text": "<the message, exact>"}. '
          "A message continued in several bubbles under one name and time is one message. No message: [].")


def _decode(data_url):
    """(media type, raw bytes) of a data: URL or a bare base64 string; ValueError when it is not a picture we read."""
    s = (data_url or "").strip()
    m = re.match(r"data:([\w/+.-]+);base64,", s)
    media = m.group(1).lower() if m else "image/jpeg"
    raw_b64 = s[m.end():] if m else s
    if media == "image/jpg":
        media = "image/jpeg"
    if media not in TYPES:
        raise ValueError("רק תמונה (JPG, PNG, WEBP)")
    try:
        raw = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("התמונה לא נקראה")
    if not raw:
        raise ValueError("תמונה ריקה")
    if len(raw) > MAX_BYTES:
        raise ValueError("התמונה גדולה מדי")
    return media, raw


def _messages(answer):
    """The model's JSON array, read defensively: [{author, time, text}] with text, at most MAX_MESSAGES."""
    a = (answer or "").strip()
    a = re.sub(r"^```(?:json)?\s*|\s*```$", "", a)
    i, j = a.find("["), a.rfind("]")
    if i < 0 or j < i:
        raise ValueError("לא זוהו הודעות בתמונה")
    try:
        got = json.loads(a[i:j + 1])
    except ValueError:
        raise ValueError("לא זוהו הודעות בתמונה")
    out = []
    for x in got if isinstance(got, list) else []:
        if not isinstance(x, dict):
            continue
        text = str(x.get("text") or "").strip()
        if not text:
            continue
        out.append({"author": (str(x["author"]).strip()[:80] if x.get("author") else None),
                    "time": (str(x["time"]).strip()[:40] if x.get("time") else None), "text": text[:2000]})
    return out[-MAX_MESSAGES:]


def read(data_url, asker=None):
    """The picture's messages: [{author, time, text}]. asker(system, content) -> the model's text (the tests' own)."""
    media, raw = _decode(data_url)
    content = [{"type": "image", "source": {"type": "base64", "media_type": media, "data": base64.b64encode(raw).decode()}},
               {"type": "text", "text": PROMPT}]
    if asker is None:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise ValueError("חסר ANTHROPIC_API_KEY בשרת")
        import anthropic
        # (the expert review: room for the model's thinking and a long screenshot; a minute and a half at most, one retry)
        client = anthropic.Anthropic(timeout=90.0, max_retries=1)
        resp = client.messages.create(model=MODEL, max_tokens=16000, system=SYSTEM,
                                      messages=[{"role": "user", "content": content}])
        if getattr(resp, "stop_reason", None) == "max_tokens":
            raise ValueError("התמונה ארוכה מדי לקריאה אחת: לחתוך אותה לשתיים")
        answer = "".join(getattr(b, "text", "") for b in resp.content)
    else:
        answer = asker(SYSTEM, content)
    return _messages(answer)


def preview(msgs, gold_off=True, ctx=None):
    """Each message with the paste box's own reading of it (parse / describe): what it would do, never done here. ctx:
    the one instrument of his open now (a bare "יש לסגור" read as it would be when sent)."""
    from .mentor import describe, off, parse
    out = []
    for m in msgs:
        p = parse(m["text"], ctx) if ctx else parse(m["text"])
        g = bool(gold_off) and off(p)
        unread = "[?]" in m["text"]  # (a word the reader couldn't make out: perhaps his "אסור". Fixed before it is sent)
        out.append({**m, "kind": p.get("kind"), "gold": g, "unread": unread,
                    "what": ("זהב מבוטל במנטור: יתעלמו ממנה" if g else
                             "⚠️ יש מילה שלא נקראה ([?]): לתקן אותה לפי התמונה לפני השליחה" if unread else describe(p))})
    return out
