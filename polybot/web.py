"""The dashboard: a small web server that shows the engine's state and takes the Live tab's controls.

Sign-in is a password page that sets a signed cookie for 30 days. The cookie is derived
from the password, so changing POLYBOT_PASSWORD signs everyone out. Wrong passwords are
rate-limited per client address.
"""
import base64
import gzip
import hashlib
import hmac
import io
import json
import logging
import os
import shutil
import re
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .equity import picture as equity_picture

log = logging.getLogger("polybot")
STATIC = os.path.join(os.path.dirname(__file__), "static")
# (the loading screens' animations, 09.11.2026: Atlas's globe turning, Polybot's cookie eaten and back)
LOADER_ART = ("/atlas-loader.svg", "/cookie-loader.svg")
# (1.544, the owner: "the Deribit and Neon tabs take ages to load": every request's time, read only, for ?view=perf)
PERF = __import__("collections").deque(maxlen=5000)
_CPU_PREV = {}


def thread_cpu():
    """{thread name: CPU seconds used so far} from /proc (Linux), the process's threads by their native id."""
    names = {t.native_id: t.name for t in threading.enumerate() if getattr(t, "native_id", None)}
    tick = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    out = {}
    try:
        for tid in os.listdir("/proc/self/task"):
            with open(f"/proc/self/task/{tid}/stat") as f:
                parts = f.read().rsplit(")", 1)[1].split()
            sec = (int(parts[11]) + int(parts[12])) / tick
            name = names.get(int(tid), "other")
            out[name] = out.get(name, 0.0) + sec
    except OSError:
        pass
    return out


def perf_view(now=None):
    """The last hour's requests by route (n, median, 90th percentile, max ms), the 20 slowest, and the CPU by thread
    since the last look (and in all)."""
    now = now or time.time()
    rows = [x for x in list(PERF) if now - x[0] <= 3600]
    by = {}
    for ts, key, ms, code in rows:
        by.setdefault(key, []).append(ms)
    routes = []
    for k, v in by.items():
        v = sorted(v)
        routes.append({"route": k, "n": len(v), "p50": round(v[len(v) // 2]), "p90": round(v[int(len(v) * 0.9)]), "max": round(v[-1])})
    routes.sort(key=lambda r: -r["p90"])
    slow = sorted(rows, key=lambda x: -x[2])[:20]
    cpu = thread_cpu()
    prev_at, prev = _CPU_PREV.get("at"), _CPU_PREV.get("cpu") or {}
    since = {k: round(v - prev.get(k, 0.0), 2) for k, v in cpu.items()} if prev_at else None
    _CPU_PREV.update(at=now, cpu=cpu)
    total = sum(cpu.values())
    return {"now": now, "routes": routes, "slowest": [{"ts": x[0], "route": x[1], "ms": round(x[2]), "code": x[3]} for x in slow],
            "cpu_total_s": round(total, 1), "cpu_by_thread_s": dict(sorted(((k, round(v, 1)) for k, v in cpu.items()), key=lambda kv: -kv[1])),
            "cpu_since_last_look": None if since is None else {"seconds": round(now - prev_at, 1),
                                                               "by_thread_s": dict(sorted(since.items(), key=lambda kv: -kv[1])[:25])},
            "loadavg": os.getloadavg() if hasattr(os, "getloadavg") else None, "cpus": os.cpu_count(),
            "locks": __import__("polybot.locktime", fromlist=["view"]).view(now),
            # (1.597) each IBKR connection's calls: their wait in its queue, behind which call, and their run
            "ibkr_calls": __import__("polybot.ibkr", fromlist=["calls_view"]).calls_view(now)}
PAGE = {}  # the page, read and compressed once (web._page)
COOKIE = "polybot_session"
SESSION_DAYS = 30
MAX_FAILURES = 10  # per address per 10 minutes

LOGIN_PAGE = """<!doctype html>
<html lang="he" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>כניסה · בוט פולימרקט</title>
<style>
:root { --bg:#f6f7f9; --panel:#fff; --text:#16181d; --muted:#646b78; --line:#e3e6eb; --accent:#3b5bdb; --bad:#c92a2a; }
@media (prefers-color-scheme: dark) { :root { --bg:#111318; --panel:#1a1d24; --text:#e8eaee; --muted:#9aa1ad; --line:#2b2f38; --accent:#7c95ff; --bad:#ff6b6b; } }
* { box-sizing: border-box; }
body { margin:0; min-height:100vh; display:grid; place-items:center; background:var(--bg); color:var(--text);
  font:16px/1.5 system-ui, -apple-system, "Segoe UI", Arial, sans-serif; padding:16px; }
form { width:100%; max-width:360px; background:var(--panel); border:1px solid var(--line); border-radius:14px; padding:24px; }
h1 { font-size:20px; margin:0 0 4px; } p { color:var(--muted); margin:0 0 18px; font-size:14px; }
input { width:100%; padding:12px; font:inherit; border:1px solid var(--line); border-radius:10px; background:var(--bg); color:var(--text); }
button { width:100%; margin-top:12px; padding:12px; font:inherit; font-weight:600; border:0; border-radius:10px; background:var(--accent); color:#fff; cursor:pointer; }
.err { color:var(--bad); font-size:14px; margin-top:10px; min-height:1.5em; }
</style></head><body>
<form method="post" action="/login">
  <h1>בוט פולימרקט</h1>
  <p>הכנס את הסיסמה כדי להיכנס.</p>
  <input type="password" name="password" autocomplete="current-password" autofocus required placeholder="סיסמה">
  <button type="submit">כניסה</button>
  <div class="err">__ERROR__</div>
</form></body></html>"""


def _act_page(icon, title, what="", token=None, path=None):
    """(1.512) The page a mentor mail's button opens: what it does, and (before it's done) the one button that does it."""
    import html as _h
    form = (f'<form method="post" action="{_h.escape(path)}"><input type="hidden" name="t" value="{_h.escape(token, quote=True)}">'
            f'<button type="submit">{_h.escape(title)}</button></form>') if token else ""
    return (f'<!doctype html><html lang="he" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>המנטור</title><style>body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#f6f7f9;color:#16181d;'
            f'font:16px/1.5 system-ui,-apple-system,"Segoe UI",Arial,sans-serif;padding:16px}}main{{max-width:420px;width:100%;background:#fff;'
            f'border:1px solid #e3e6eb;border-radius:14px;padding:24px}}p{{color:#646b78;font-size:14px}}button{{width:100%;margin-top:12px;'
            f'padding:14px;font:inherit;font-weight:600;border:0;border-radius:10px;background:#3b5bdb;color:#fff}}'
            f'@media (prefers-color-scheme: dark){{body{{background:#111318;color:#e8eaee}}main{{background:#1a1d24;border-color:#2b2f38}}p{{color:#9aa1ad}}}}'
            f'</style></head><body><main><h1 style="font-size:20px;margin:0 0 8px">{icon} {_h.escape(title if not token else "המנטור: " + title)}</h1>'
            f'<p>{_h.escape(what)}</p>{form}</main></body></html>').encode()


def session_token(password):
    """What the session cookie holds: a keyed hash of the password, never the password."""
    return hmac.new(hashlib.sha256(password.encode()).digest(), b"polybot-session-v1", hashlib.sha256).hexdigest()


def password_matches(given, password):
    # Compare as bytes: hmac.compare_digest rejects str with non-ASCII characters
    # (a Hebrew password would crash the check instead of passing it).
    return hmac.compare_digest(given.strip().encode(), password.encode())


ATLAS_AUDIT_KEYS = ("paper", "ibkr", "ibkr_values", "ibkr_alerts", "settings", "sizing", "big4", "big4_brain", "lab",
                    "livelab", "livelab_board", "livelab_days", "livelab_real", "shadow_pb", "shadow_preclose",
                    "shadow_preclose_days", "burst_shadow_20261203", "regime_split_20261124", "streaks", "audit", "brain",
                    "live_max_open_30", "notes", "deep_review", "focus_20261123")
_SECRET_WORDS = ("account", "acct", "token", "password", "secret", "apikey", "api_key", "cookie", "session")
_ACCOUNT_RE = re.compile(r"\b(?:U|DU|DF|F)\d{5,9}\b")


def _redact(x):
    """(1.555) The audit's data without an account number, a key or a token: such a field dropped, an account id masked."""
    if isinstance(x, dict):
        return {k: _redact(v) for k, v in x.items() if not any(w in str(k).lower() for w in _SECRET_WORDS)}
    if isinstance(x, list):
        return [_redact(v) for v in x]
    if isinstance(x, str):
        return _ACCOUNT_RE.sub("[account]", x)
    return x


def make_handler(engine, password=None):
    password = (password or "").strip() or None
    token = session_token(password) if password else None
    failures = {}  # address -> [timestamps]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass  # keep the console for trading events

        @property
        def route(self):
            return urllib.parse.urlsplit(self.path).path

        def _client(self):
            # Behind the hosting platform's proxy the real address is the first forwarded one.
            forwarded = self.headers.get("X-Forwarded-For")
            return forwarded.split(",")[0].strip() if forwarded else self.client_address[0]

        def _authorized(self):
            if not password:
                return True
            cookies = {}
            for part in (self.headers.get("Cookie") or "").split(";"):
                name, _, value = part.strip().partition("=")
                cookies[name] = value
            if hmac.compare_digest(cookies.get(COOKIE, "").encode(), token.encode()):
                return True
            header = self.headers.get("Authorization", "")
            if header.startswith("Basic "):  # still accepted, for scripts
                try:
                    _, _, given = base64.b64decode(header[6:]).decode("utf-8").partition(":")
                except (ValueError, UnicodeDecodeError):
                    return False
                return password_matches(given, password)
            return False

        def _send(self, code, body, content_type="application/json; charset=utf-8", headers=()):
            if self.command == "POST":  # (a click done: the page's next look waits for data that saw it; 06.11.2026)
                cache = engine.__dict__.get("state_cache")
                if cache is not None:
                    cache.touch()
                if self.path.startswith("/api/atlas"):  # (his click in Atlas: its next page waits for what it changed)
                    engine.atlas.__dict__["_view_gen"] = engine.atlas.__dict__.get("_view_gen", 0) + 1
                elif self.path.startswith("/api/paper_tests"):  # (a winner made, moved, removed: the card afresh)
                    engine.papertests.__dict__.pop("_view_hit", None)
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            compress = len(data) > 1024 and "gzip" in (self.headers.get("Accept-Encoding") or "")
            if compress:
                # The dashboard refreshes every few seconds; hosts meter bandwidth.
                data = gzip.compress(data, compresslevel=5)
            self._code = code
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            if compress:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def _page(self):
            """The page: read and compressed once (half a megabyte), not on every opening; the browser
            keeps it and asks only whether it changed (a version deployed: a new one)."""
            path = os.path.join(STATIC, "index.html")
            mtime = os.path.getmtime(path)
            if PAGE.get("mtime") != mtime:
                with open(path, "rb") as f:
                    raw = f.read()
                PAGE.update(mtime=mtime, raw=raw, gz=gzip.compress(raw, compresslevel=9),
                            etag='"%s"' % hashlib.sha256(raw).hexdigest()[:20])
            if self.headers.get("If-None-Match") == PAGE["etag"]:
                self.send_response(304)
                self.send_header("ETag", PAGE["etag"])
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return
            gz = "gzip" in (self.headers.get("Accept-Encoding") or "")
            data = PAGE["gz"] if gz else PAGE["raw"]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            if gz:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("ETag", PAGE["etag"])
            self.send_header("Cache-Control", "no-cache")  # (kept, and checked again on every opening)
            self.end_headers()
            self.wfile.write(data)

        def _import(self):
            """Carry on from another server: the export ZIP replaces this one's data, then the
            program restarts on it (the hosting platform starts it again)."""
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= 200 * 1024 * 1024:
                self._send(400, {"error": "קובץ ריק או גדול מדי"})
                return
            with tempfile.TemporaryFile() as f:
                left = length
                while left:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        break
                    f.write(chunk)
                    left -= len(chunk)
                f.seek(0)
                try:
                    engine.stop()
                    counts = engine.import_data(f)
                except Exception as e:
                    log.exception("Import failed")
                    self._send(400, {"error": f"{type(e).__name__}: {e}"})
                    return
            self._send(200, {"ok": True, "rows": counts})
            log.warning("Imported %s; restarting on the new data", counts)
            threading.Timer(1.0, lambda: os._exit(3)).start()  # the platform starts it again

        def _export(self):
            """The data download: built into a temporary file, then streamed (the full one is large)."""
            full = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("what", [""])[0] == "full"
            name = time.strftime("polybot-%Y%m%d-%H%M", time.gmtime()) + ("-full" if full else "") + ".zip"
            with tempfile.TemporaryFile() as f:
                try:
                    engine.export(f, full=full)
                except Exception as e:
                    log.exception("Export failed")
                    self._send(500, {"error": f"{type(e).__name__}: {e}"})
                    return
                size = f.tell()
                f.seek(0)
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", f'attachment; filename="{name}"')
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                shutil.copyfileobj(f, self.wfile, 1 << 20)

        def _research_live(self):
            """The research's data, read only, for the assistant (the owner, 29.11.2026: "isn't it better to build a system
            that lets you see all the data, to the last second?"): the key in RESEARCH_READ_TOKEN (a secret the owner sets
            on the server; without it, nothing), in the X-Research-Token header. Nothing here trades, changes a setting or
            shows a key: ?view=brain|maker (the maker's cards, as the page has them), or ?table=<one of the market maker's
            tables in the light file>&since=<unix seconds> (its rows, at most 20,000), or nothing: the list of tables."""
            key = os.environ.get("RESEARCH_READ_TOKEN") or ""
            if not key:
                self._send(503, {"error": "RESEARCH_READ_TOKEN not set on the server"})
                return
            if not hmac.compare_digest((self.headers.get("X-Research-Token") or "").encode(), key.encode()):
                self._send(401, {"error": "bad token"})
                return
            from . import export as _export
            T = engine.papertests
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            view = (q.get("view") or [""])[0]
            try:
                if view == "brain":
                    self._send(200, T.brain_view())
                    return
                if view == "atlas_orders":
                    # (1.499; the owner, 03.12.2026: "Atlas's entry orders almost never fill": the orders sent to IBKR and
                    #  what became of each, and the simulation's book, from Atlas's own file opened read only)
                    import sqlite3
                    E = engine.equities.store.path
                    db = sqlite3.connect(f"file:{E}?mode=ro", uri=True, timeout=5)
                    try:
                        kv = {k: json.loads(v) for k, v in db.execute(
                            "SELECT key, value FROM atlas_kv WHERE key IN ('ibkr', 'paper', 'notes', 'shadow_pb', 'settings', 'mentor', 'ibkr_alerts', 'shadow_preclose', 'shadow_preclose_days', 'mentor_videos', 'mentor_book', 'mentor_unclear', 'mentor_multi', 'mentor_relay', 'mentor_inbox_log', 'mentor_night')").fetchall()}
                    finally:
                        db.close()
                    trim = lambda d: {k: (v[-400:] if isinstance(v, list) else v) for k, v in (d or {}).items()} if isinstance(d, dict) else d
                    I = kv.get("ibkr") or {}
                    self._send(200, {"orders": I.get("orders") or {}, "paper": trim(kv.get("paper")),
                                     "notes": (kv.get("notes") or [])[-300:] if isinstance(kv.get("notes"), list) else kv.get("notes"),
                                     "shadow_pb": kv.get("shadow_pb") or {},
                                     # (1.511: the pre-close shadow card, its signals and the days it looked)
                                     "shadow_preclose": kv.get("shadow_preclose") or {},
                                     "shadow_preclose_days": kv.get("shadow_preclose_days") or {},
                                     "mentor": kv.get("mentor") or {},  # (1.502: his messages and what became of each)
                                     "mentor_videos": kv.get("mentor_videos") or {},  # (1.517: his videos, information only)
                                     # (1.527: the mirror book in the shadow, and what wasn't understood)
                                     "mentor_book": kv.get("mentor_book") or {}, "mentor_unclear": kv.get("mentor_unclear") or [],
                                     "mentor_multi": kv.get("mentor_multi") or {},  # (1.530: the splitter, in the shadow)
                                     "mentor_night": kv.get("mentor_night") or {},  # (1.533: his messages at night, in the shadow)
                                     "mentor_relay": kv.get("mentor_relay") or {},  # (1.531: the relay's beat and canary)
                                     # (1.532: every request to the inbox, its answer and what became of it; never the key)
                                     "mentor_inbox_log": kv.get("mentor_inbox_log") or {},
                                     "alerts": kv.get("ibkr_alerts"),
                                     "lanes": (kv.get("settings") or {}).get("lanes"),
                                     "now": time.time()})
                    return
                if view == "atlas_audit":
                    # (1.555; the owner & advisor, 11.12.2026: "the audit export of the current autonomous Atlas", read only:
                    #  one kv key of Atlas's own file a call, from a fixed list (never the mentor's or a manual ticket's), with
                    #  any account number, key or token taken out. No key given: the list with each one's size)
                    import sqlite3
                    E = engine.equities.store.path
                    want = (q.get("key") or [""])[0]
                    db = sqlite3.connect(f"file:{E}?mode=ro", uri=True, timeout=5)
                    try:
                        if not want:
                            ks = ",".join("?" * len(ATLAS_AUDIT_KEYS))
                            rows = db.execute(f"SELECT key, LENGTH(value) FROM atlas_kv WHERE key IN ({ks})", ATLAS_AUDIT_KEYS).fetchall()
                            self._send(200, {"keys": {k: n for k, n in rows}, "now": time.time()})
                            return
                        if want not in ATLAS_AUDIT_KEYS:
                            self._send(404, {"error": "not an audit key", "keys": list(ATLAS_AUDIT_KEYS)})
                            return
                        r = db.execute("SELECT value FROM atlas_kv WHERE key=?", (want,)).fetchone()
                    finally:
                        db.close()
                    self._send(200, {"key": want, "value": _redact(json.loads(r[0])) if r else None, "now": time.time()})
                    return
                if view == "aiscan":
                    # (1.507: the AI-launch shadow, aiscan.py: the last 50 signals with their price snapshots, the sources' health)
                    A = getattr(engine, "aiscan", None)
                    self._send(200, A.view()) if A else self._send(404, {"error": "aiscan not running"})
                    return
                if view == "radar":
                    # (the floor & ceiling radar's feed: IBKR or Yahoo, how fresh, the marks kept; read only)
                    A = getattr(engine, "atlas", None)
                    self._send(200, A.radar.health()) if A else self._send(404, {"error": "atlas not running"})
                    return
                if view in ("discovery", "discovery_zip"):
                    # (1.584: the radar's black box and its three shadow arms, discovery.py: shadow only; read only here)
                    A = getattr(engine, "atlas", None)
                    D = getattr(A, "discovery", None) if A else None
                    if D is None:
                        self._send(404, {"error": "discovery not running"})
                    elif view == "discovery":
                        self._send(200, {"health": D.health(), "summary": D.summary()})
                    else:
                        name, body = D.export()
                        self._send(200, body, "application/zip", [("Content-Disposition", f'attachment; filename="{name}"')])
                    return
                if view in ("owner_brain", "owner_brain_zip"):
                    # (1.605: the owner brain, owner_brain.py: every owner action on the radar with its snapshot; read only)
                    A = getattr(engine, "atlas", None)
                    B = getattr(getattr(A, "radar", None), "brain", None) if A else None
                    if B is None:
                        self._send(404, {"error": "owner brain not running"})
                    elif view == "owner_brain":
                        since = float((q.get("since") or ["0"])[0] or 0)
                        self._send(200, {"summary": B.summary(), "rows": B.rows(since, 5000)})
                    else:
                        name, body = B.export()
                        self._send(200, body, "application/zip", [("Content-Disposition", f'attachment; filename="{name}"')])
                    return
                if view == "radar_trades":
                    # (1.570: the trading mode's ledger: entries, adds, exits, the stop and target asked, the mark near)
                    import sqlite3
                    db = sqlite3.connect(f"file:{engine.equities.store.path}?mode=ro", uri=True, timeout=5)
                    try:
                        has = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='radar_trades'").fetchone()
                        cur = db.execute("SELECT * FROM radar_trades ORDER BY id DESC LIMIT 500") if has else None
                        cols = [d[0] for d in cur.description] if cur else []
                        rows = [dict(zip(cols, r)) for r in cur.fetchall()] if cur else []
                    finally:
                        db.close()
                    for r in rows:
                        r.pop("account", None)  # (never an account number out of here)
                    self._send(200, {"trades": rows, "now": time.time()})
                    return
                if view == "radar_quality":
                    # (1.610: the signal quality v1's log, signal_quality.py: each live mark's score, its pillars, its
                    #  lock delay and its outcome; read only, its own read-only connection)
                    import sqlite3
                    since = float((q.get("since") or ["0"])[0] or 0)
                    db = sqlite3.connect(f"file:{engine.equities.store.path}?mode=ro", uri=True, timeout=5)
                    try:
                        has = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='radar_quality'").fetchone()
                        cur = (db.execute("SELECT * FROM radar_quality WHERE close_ts >= ? ORDER BY id DESC LIMIT 20000", (since,))
                               if has else None)
                        cols = [d[0] for d in cur.description] if cur else []
                        rows = [dict(zip(cols, r)) for r in cur.fetchall()] if cur else []
                    finally:
                        db.close()
                    self._send(200, {"rows": rows, "now": time.time()})
                    return
                if view == "perf":
                    # (1.544: every request's time and the CPU by thread: why a tab is slow)
                    self._send(200, perf_view())
                    return
                if view == "deribit":
                    # (1.544: the 🐸 Deribit tab's own data, as the page gets it)
                    self._send(200, engine.papertests.deribit.view())
                    return
                if view == "neon":
                    # (1.544: 💠 Neon › strategy 1's tab data, as the page gets it)
                    self._send(200, engine.papertests.arbx.view_neon())
                    return
                if view == "fairbot":
                    # (1.535: 💠 Neon › strategy 2, FairBot, as its tab shows it)
                    F = getattr(engine, "fairbot", None)
                    self._send(200, F.state()) if F else self._send(404, {"error": "fairbot not running"})
                    return
                if view == "arb":
                    # (1.506: the structural arbitrage shadow, arb.py: opportunities a day, net edge, 1 s / 3 s survival, its card)
                    self._send(200, T.arbx.view())
                    return
                if view == "tests":
                    # (1.503; the owner, 04.12.2026: "go over the three kinds of research on the board": the research zone's
                    #  card as the page has it: the maker, Bitcoin against Deribit, and the arbitrage scan)
                    self._send(200, T.view())
                    return
                if view == "ab":
                    self._send(200, T.ab_card())
                    return
                if view == "maker":
                    W = T.winners()
                    key_ = T._improve_key()
                    self._send(200, T.winner_view(key_, W[key_], time.time()) if key_ in W else {"none": True})
                    return
                # (its own read-only connection: the bot's own, and its lock, are never held by a read from here)
                import sqlite3
                db = sqlite3.connect(f"file:{T.path}?mode=ro", uri=True, timeout=5)
                try:
                    tables = _export.maker_tables(db)
                    name = (q.get("table") or [""])[0]
                    if not name:
                        self._send(200, {"tables": sorted(tables), "now": time.time()})
                        return
                    if name not in tables:
                        self._send(404, {"error": "no such table", "tables": sorted(tables)})
                        return
                    sql, args = tables[name]
                    since = float((q.get("since") or ["0"])[0] or 0)
                    # (1.503: since is applied before the 20,000 rows' cap, not after it: the cap took the oldest rows
                    #  first, and a long table's recent ones never came; a table by the day (mm_rew) by its day)
                    cols = [d[0] for d in db.execute(f"SELECT * FROM ({sql}) LIMIT 0", args).description]
                    ts_col = next((c for c in ("ts", "hour", "first", "t0", "day") if c in cols), None)
                    where, wargs = "", ()
                    if since and ts_col:
                        where = f" WHERE {ts_col} >= ?"
                        wargs = (time.strftime("%Y-%m-%d", time.gmtime(since)) if ts_col == "day" else since,)
                    cur = db.execute(f"SELECT * FROM ({sql}){where} LIMIT 20000", tuple(args) + wargs)
                    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
                finally:
                    db.close()
                self._send(200, {"table": name, "columns": cols, "rows": rows, "now": time.time()})
            except Exception as e:
                self._send(500, {"error": f"{type(e).__name__}: {e}"[:300]})

        def _mentor_act(self):
            """(1.512) A mentor mail's button: its signed token is the key (no sign-in: the owner's phone's mail). GET
            shows what it will do and a button; only that button's POST does it (a scanner that opens links does
            nothing)."""
            from .mentor import ACT_PATH, act_check
            if self.command == "POST":
                try:
                    length = max(0, min(int(self.headers.get("Content-Length") or 0), 4096))
                except ValueError:
                    length = 0
                form = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
                t = (form.get("t") or [""])[0]
            else:
                t = (urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("t") or [""])[0]
            m = engine.atlas.mentor
            try:
                sig_id, choice = act_check(t)
            except ValueError as e:
                self._send(400, _act_page("⚠️", str(e)), "text/html; charset=utf-8")
                return
            sig = m._state()["signals"].get(sig_id)
            if not sig:
                self._send(404, _act_page("⚠️", "האיתות לא נמצא"), "text/html; charset=utf-8")
                return
            label = dict((c, l) for c, l in m.choices(sig)).get(choice, "דלג" if choice == "no" else "אשר")
            what = f"{sig.get('symbol') or ''} · {sig.get('what') or ''}"
            if sig["status"] not in ("waiting", "armed", "queued", "unsupported", "off"):
                self._send(200, _act_page("ℹ️", f"כבר לא ממתין ({sig['status']}): {sig.get('why') or ''}", what), "text/html; charset=utf-8")
                return
            if self.command != "POST":
                self._send(200, _act_page("✋", label, what, t, ACT_PATH), "text/html; charset=utf-8")
                return
            try:
                out = m.decide(sig_id, choice != "no", choice=choice if choice not in ("yes", "no") else None)
                self._send(200, _act_page("✅" if choice != "no" else "⏭️", f"{label}: {out.get('status')}",
                                          f"{what} · {out.get('why') or ''}"), "text/html; charset=utf-8")
            except ValueError as e:
                self._send(409, _act_page("⚠️", str(e), what), "text/html; charset=utf-8")

        def _mentor_inbox(self):
            """The mentor's messages from a relay (the owner's phone or computer): the key in MENTOR_INBOX_TOKEN
            (a secret the owner sets on the server), in the X-Mentor-Token header or ?token=. The body: JSON
            {"text", "author" / "title", "id"}, or the message itself as plain text (?author=). (1.532: every request
            logged in atlas_kv mentor_inbox_log when its key is right; a wrong / no key only counted; never the key)"""
            relay = engine.atlas.mentor.relay
            body, author = {}, None

            def note(code, out=None, error=None):
                try:
                    relay.log_inbox(code, out, author, body.get("text"), error)
                except Exception as e:
                    log.warning("relay inbox log: %s", e)

            def bad(code):  # (the chaos review: a wrong / no key keeps nothing it carried; counted in memory)
                try:
                    relay.bad_key(code)
                except Exception as e:
                    log.warning("relay inbox bad key: %s", e)
            q = self._relay_key(fail=bad)
            if q is None:
                return
            length = max(0, min(int(self.headers.get("Content-Length") or 0), 20000))
            raw = self.rfile.read(length).decode("utf-8", "replace") if length else ""
            try:
                body = json.loads(raw)
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                body = {"text": raw}
            author = body.get("author") or body.get("title") or (q.get("author") or [None])[0]
            try:  # (1.531, the chaos review: any authenticated POST of the relay is its beat too)
                relay.beat({}, source="inbox")
            except Exception as e:
                log.warning("relay beat from the inbox: %s", e)
            try:
                out = engine.atlas.mentor.receive(str(body.get("text") or ""), author and str(author)[:200], "inbox",
                                                  body.get("id") and str(body["id"])[:64])
            except ValueError as e:
                note(400, error=f"ValueError: {e}")
                self._send(400, {"error": str(e)})
                return
            except Exception as e:
                note(500, error=type(e).__name__)
                raise
            note(200, out)
            if out.get("canary"):  # (1.531: the relay's check, recorded: nothing else)
                self._send(200, {"ok": True, "canary": True})
                return
            self._send(200, {"ok": True, "status": out.get("status"), "what": out.get("what")})

        def _relay_key(self, fail=None):
            """The relay's key (MENTOR_INBOX_TOKEN), in X-Mentor-Token or ?token=: the query, or None (answered: 503 unset,
            401 wrong; fail(code) told first, 1.532)."""
            key = os.environ.get("MENTOR_INBOX_TOKEN") or ""
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            given = self.headers.get("X-Mentor-Token") or (q.get("token") or [""])[0]
            if not key:
                fail and fail(503)
                self._send(503, {"error": "MENTOR_INBOX_TOKEN not set on the server"})
                return None
            if not hmac.compare_digest(given.encode(), key.encode()):
                fail and fail(401)
                self._send(401, {"error": "bad token"})
                return None
            return q

        def _mentor_heartbeat(self):
            """(1.531) The relay phone's heartbeat: {"battery", "last_discord", "note"}, all optional; the inbox's key."""
            if self._relay_key() is None:
                return
            length = max(0, min(int(self.headers.get("Content-Length") or 0), 4000))
            raw = self.rfile.read(length).decode("utf-8", "replace") if length else ""
            try:
                body = json.loads(raw) if raw.strip() else {}
            except ValueError:
                body = {"note": raw}
            self._send(200, engine.atlas.mentor.relay.beat(body if isinstance(body, dict) else {}))

        def _redirect(self, location, headers=()):
            self._send(303, b"", "text/plain", headers=(("Location", location), *headers))

        def _login_page(self, error="", code=200):
            self._send(code, LOGIN_PAGE.replace("__ERROR__", error).encode(), "text/html; charset=utf-8")

        def _guard(self):
            if self._authorized():
                return True
            if self.route.startswith("/api/"):
                self._send(401, {"error": "sign in required"})
            else:
                self._redirect("/login")
            return False

        def _timed(self, fn):
            t0 = time.perf_counter()
            try:
                fn()
            finally:
                if self.route.startswith("/api/") or self.route in ("/", "/login"):
                    q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                    key = self.command + " " + self.route + ("?view=" + q["view"][0] if "view" in q else "")
                    PERF.append((time.time(), key, (time.perf_counter() - t0) * 1000, getattr(self, "_code", None)))

        def do_GET(self):
            self._timed(self._do_get)

        def do_POST(self):
            self._timed(self._do_post)

        def _do_get(self):
            if self.route == "/healthz":  # for the hosting platform's health check; reveals nothing
                self._send(200, {"ok": True})
                return
            if self.route == "/gwz":  # (the gateway's watch, a GitHub workflow: up or down and for how long; nothing else)
                self._send(200, engine.atlas.gateway_public() if getattr(engine, "atlas", None) else {"on": False, "up": True})
                return
            if self.route == "/api/boot":  # (the "updating" page, before any sign-in: the bot is up; reveals nothing)
                self._send(200, {"done": True})
                return
            if self.route in LOADER_ART:  # (the loading screens' pictures: before any sign-in too; they reveal nothing)
                with open(os.path.join(STATIC, self.route[1:]), "rb") as f:
                    self._send(200, f.read(), "image/svg+xml")
                return
            if self.route == "/health":
                # For an outside uptime monitor: 503 while any alert is open (feeds down,
                # data not persisted), so a monitor can mail when the bot is in trouble or gone.
                problems = engine._alerts(time.time())
                self._send(503 if problems else 200, {"ok": not problems, "problems": len(problems)})
                return
            if self.route == "/api/research/live":  # (read only, by its own key: no sign-in; see _research_live)
                self._research_live()
                return
            if self.route == "/m/act":  # (1.512: a mentor mail's button, by its own signed token: no sign-in)
                self._mentor_act()
                return
            if self.route == "/login":
                if self._authorized():
                    self._redirect("/")
                else:
                    self._login_page()
                return
            if self.route == "/logout":
                self._redirect("/login", headers=(("Set-Cookie", f"{COOKIE}=; Path=/; Max-Age=0"),))
                return
            if not self._guard():
                return
            if self.route in ("/", "/index.html"):
                self._page()
            elif self.route == "/api/export":
                self._export()
            elif self.route.startswith("/api/atlas/ticket/"):
                # (the trade ticket's reads: the symbols as they are typed, a chart in any time frame, a stock's picture)
                from . import ticket
                qs = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).items()}
                try:
                    if self.route == "/api/atlas/ticket/search":
                        self._send(200, {"items": ticket.search(qs.get("q", ""))})
                    elif self.route == "/api/atlas/ticket/chart":
                        self._send(200, ticket.chart(qs.get("symbol", ""), qs.get("tf", "1d")))
                    elif self.route == "/api/atlas/ticket/info":
                        self._send(200, engine.atlas.ticket_info(qs.get("symbol", ""), qs.get("side", "long")))
                    else:
                        self._send(404, {"error": "not found"})
                except ValueError as e:
                    self._send(400, {"error": str(e)})
                except Exception as e:
                    self._send(502, {"error": f"מקור הנתונים לא ענה: {type(e).__name__}"})
            elif self.route == "/api/archive":
                self._send(200, engine.archive_view())
            elif self.route == "/api/archive/file":
                # (one archive file, unzipped: a CSV Excel opens; only a plain name inside the archive's folder)
                from . import archive
                name = (urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("name") or [""])[0]
                text = archive.read_csv(engine.store.path, name)
                if text is None:
                    self._send(404, {"error": "אין קובץ כזה"})
                else:
                    self._send(200, ("\ufeff" + text).encode("utf-8"), "text/csv; charset=utf-8",
                               [("Content-Disposition", f'attachment; filename="{name[:-3]}"')])
            elif self.route == "/api/export/status":
                self._send(200, engine.export_job().status())
            elif self.route == "/api/export/file":
                got = engine.export_job().file()
                if not got:
                    self._send(404, {"error": "אין קובץ מוכן: לחץ שוב על ההורדה"})
                    return
                path, name = got
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", f'attachment; filename="{name}"')
                self.send_header("Content-Length", str(os.path.getsize(path)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                with open(path, "rb") as f:
                    shutil.copyfileobj(f, self.wfile, 1 << 20)
            elif self.route == "/api/export/bets":
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                mode = "live" if (q.get("mode") or [""])[0] == "live" else "sim"
                data = engine.bets_csv(mode, int((q.get("days") or ["14"])[0] or 14)).encode("utf-8")
                name = time.strftime(f"polybot-{mode}-trades-%Y%m%d-%H%M", time.gmtime()) + ".csv"
                self._send(200, data, "text/csv; charset=utf-8", [("Content-Disposition", f'attachment; filename="{name}"')])
            elif self.route == "/api/drop":
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                self._send(200, engine.drop_view((q.get("cut") or [None])[0]))
            elif self.route == "/api/pulse":
                self._send(200, engine.pulse())
            elif self.route == "/api/heart":
                self._send(200, engine.heart())
            elif self.route == "/api/align":
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query or "")
                try:
                    days = float((q.get("days") or ["3"])[0])
                except ValueError:
                    days = 3.0
                self._send(200, engine.align_view(days))
            elif self.route == "/api/atlas/big4":
                self._send(200, engine.atlas.big4.view())
            elif self.route == "/api/atlas/radar":
                # (the floor & ceiling radar: ?tfs=1m,1m,5m,1d (one a chart) &preset=balanced &spring=1 &since=PLTR:1m:<ts>,...)
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query or "")
                tfs = [t for t in ((q.get("tfs") or ["1m"])[0]).split(",") if t] or ["1m"]
                since = {}
                for part in ((q.get("since") or [""])[0]).split(","):
                    bits = part.rsplit(":", 1)
                    if len(bits) == 2 and bits[1].isdigit():
                        since[bits[0]] = int(bits[1])
                try:
                    self._send(200, engine.atlas.radar.view(tfs, (q.get("preset") or ["balanced"])[0],
                                                            (q.get("spring") or ["1"])[0] != "0", since))
                except ValueError as e:
                    self._send(400, {"error": str(e)})
            elif self.route == "/api/atlas/radar/semi":  # (1.591: the semi-automatic mode's bar, armed stocks, positions)
                try:
                    self._send(200, engine.atlas.radar.semi.view())
                except Exception as e:
                    self._send(502, {"error": f"{type(e).__name__}: {e}"[:300]})
            elif self.route == "/api/atlas/radar/semi/ledger":
                self._send(200, {"rows": engine.atlas.radar.semi.ledger(100, net=True)})
            elif self.route == "/api/atlas/discovery":  # (1.584: the black box's state and the arms' verdicts)
                D = engine.atlas.discovery
                self._send(200, {"health": D.health(), "summary": D.summary()})
            elif self.route in ("/api/atlas/brain/export", "/api/atlas/brain"):  # (1.605: owner-brain-YYYYMMDD.zip)
                OB = getattr(engine.atlas.radar, "brain", None)
                if OB is None:
                    self._send(404, {"error": "owner brain not running"})
                elif self.route == "/api/atlas/brain":
                    self._send(200, OB.summary())
                else:
                    name, body = OB.export()
                    self._send(200, body, "application/zip", [("Content-Disposition", f'attachment; filename="{name}"')])
            elif self.route == "/api/atlas/discovery/export":  # (1.584: radar-discovery-YYYYMMDD.zip)
                name, body = engine.atlas.discovery.export()
                self._send(200, body, "application/zip", [("Content-Disposition", f'attachment; filename="{name}"')])
            elif self.route in ("/api/atlas/radar/search", "/api/atlas/radar/trade", "/api/atlas/radar/ledger",
                                "/api/atlas/radar/history"):
                # (1.570: the watchlist's search with IBKR, the trading mode's chart and position, its ledger)
                q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query or "").items()}
                R = engine.atlas.radar
                try:
                    if self.route == "/api/atlas/radar/search":
                        self._send(200, {"items": R.search(q.get("q", ""))})
                    elif self.route == "/api/atlas/radar/ledger":
                        self._send(200, {"trades": R.trade.ledger(int(q.get("limit") or 50))})
                    elif self.route == "/api/atlas/radar/history":  # (1.602: the trades' history tab)
                        # (1.611, the owner: SIM / Real / Both: the semi robot's SIM trades from its ledger beside the real)
                        lim = min(500, int(q.get("limit") or 100))
                        mode = q.get("mode") or "real"
                        real = R.trade.history(lim) if mode in ("real", "both") else []
                        sim = R.semi.sim_history(lim) if mode in ("sim", "both") and getattr(R, "semi", None) else []
                        both = sorted(real + sim, key=lambda t: t.get("opened") or 0, reverse=True)[:lim]
                        self._send(200, {"trades": both, "mode": mode})
                    else:
                        since = int(q.get("since") or 0) if str(q.get("since") or "0").isdigit() else 0
                        self._send(200, R.trade.state(q.get("sym", ""), q.get("tf", "1m"), q.get("preset", "balanced"),
                                                      q.get("spring", "1") != "0", since))
                except ValueError as e:
                    self._send(400, {"error": str(e)})
                except Exception as e:
                    self._send(502, {"error": f"{type(e).__name__}: {e}"[:300]})
            elif self.route == "/api/atlas/big4/day":  # (a day of the four as candles: ?day=2026-11-24, or the session now)
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query or "")
                self._send(200, engine.atlas.big4.day_view((q.get("day") or [None])[0]))
            elif self.route == "/api/atlas":
                # (?fast=1: the account, positions and prices only, for the page's every-second look; 04.11.2026)
                fast = "fast=1" in (urllib.parse.urlsplit(self.path).query or "")
                self._send(200, engine.atlas.view(fast=True) if fast else
                           dict(engine.atlas.view(), mail=engine.notifier.atlas_mail.status(), research_hidden=engine.research_hidden()))
            elif self.route == "/api/eq":
                self._send(200, engine.equities.view())
            elif self.route == "/api/market_check":
                self._send(200, dict(engine.market_check or {"groups": [], "pending": True}, side_check=engine.trade_side_check))
            elif self.route == "/api/atlas/portbot":
                # (the portfolio bot's tab: its rules, its mode, its book, its trades, its history; 17.11.2026)
                self._send(200, engine.atlas.portbot.view())
            elif self.route == "/api/paper_tests":
                # (the two paper tests' card: the maker and the ladder, four weeks, no money; 17.11.2026)
                self._send(200, engine.papertests.view())
            elif self.route == "/api/paper_tests/ab":
                # (1.541: the maker's shadow card "A + B", the owner's yes of 10.12.2026; the lab only)
                self._send(200, engine.papertests.ab_card())
            elif self.route == "/api/paper_tests/improve":
                # (the card "improving the one that runs" in the control centre's research; 27.11.2026)
                self._send(200, engine.papertests.improve_view())
            elif self.route == "/api/deribit/wins":
                # (1.514: the cash register's toast while the page is hidden: just its wins, every minute)
                self._send(200, engine.papertests.deribit.wins())
            elif self.route == "/api/neon":
                # (1.534: 💠 Neon, the arbitrage's real-money tab)
                self._send(200, engine.papertests.arbx.view_neon())
            elif self.route == "/api/neon/export":
                # (1.538: the control centre's "מידע מלא ניאון💠": Neon's full picture for an outside advisor, read only)
                from . import neon_export
                buf = io.BytesIO()
                try:
                    neon_export.build(engine, buf)
                except Exception as e:
                    log.exception("Neon export failed")
                    self._send(500, {"error": f"{type(e).__name__}: {e}"})
                    return
                name = time.strftime("neon-full-%Y%m%d-%H%M", time.gmtime()) + ".zip"
                self._send(200, buf.getvalue(), "application/zip", [("Content-Disposition", f'attachment; filename="{name}"'),
                                                                    ("Cache-Control", "no-store")])
            elif self.route == "/api/fairbot/state":
                # (1.535: 💠 Neon › strategy 2, FairBot: its feeds, markets, quotes, positions, trades and daily P&L;
                #  1.546: the last pass's snapshot, never waiting for a pass)
                F = getattr(engine, "fairbot", None)
                self._send(200, F.state_now()) if F else self._send(404, {"error": "fairbot not running"})
            elif self.route == "/api/deribit/window":
                # (1.585: one open position's window: both its books, sell / lock / hold / add; read only, refreshed while open)
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                try:
                    pid = int((q.get("id") or [""])[0])
                except ValueError:
                    self._send(400, {"error": "id"})
                    return
                try:
                    res = engine.papertests.deribit.window(pid)
                except Exception as e:
                    log.warning("deribit window: %s", e)
                    res = {"error": "הקריאה נכשלה, נסה שוב", "retry": True}
                self._send(200 if "error" not in res else 503 if res.get("retry") else 400, res)
            elif self.route == "/api/deribit":
                # (the 🐸 Deribit tab: the ladder's real-money pilot, its money, its charts, its research cards; 04.12.2026)
                self._send(200, engine.papertests.deribit.view())
            elif self.route == "/api/paper_tests/brain":
                # (the card "the living brain": what of it runs in real money, its senses, its research; 28.11.2026)
                self._send(200, engine.papertests.brain_view())
            elif self.route == "/api/live/approvals":
                # (what the account has allowed Polymarket's contracts, the V2 ones among them: read only; 24.11.2026)
                live = engine.live
                self._send(200, (live.approvals() if live else None) or {"none": True})
            elif self.route == "/api/proof":
                # (the proof test's card: its state, its numbers on the real fills, its checkpoints; 16.11.2026)
                which = (urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("which") or ["a"])[0]
                try:
                    self._send(200, engine.proof_view(which))
                except ValueError as e:
                    self._send(400, {"error": str(e)})
            elif self.route in ("/api/atlas/deep_review", "/api/deep_review"):
                # (the deep review of the strategies: its state, its report and its suggestions; 15.11.2026)
                self._send(200, (engine.atlas if "atlas" in self.route else engine).deep_review_view())
            elif self.route == "/api/lab/board":
                # The whole lab table (the dashboard's state carries only its top 40), for sorting.
                self._send(200, {"board": (engine.lab or {}).get("board", [])})
            elif self.route == "/api/state":
                if getattr(engine, "streaming", False):
                    # (on the server: the data worked out in the background, answered at once; 06.11.2026)
                    cache = engine.__dict__.get("state_cache")
                    if cache is None:
                        from .statecache import StateCache
                        cache = engine.__dict__.setdefault("state_cache", StateCache(engine))
                    snap = cache.get()
                    if snap is None:
                        # (just started: the first pass is still being worked out; the page says so and asks again)
                        self._send(503, {"warming": True, "error": cache.error})
                        return
                    gz = "gzip" in (self.headers.get("Accept-Encoding") or "")
                    data = snap["gz"] if gz else snap["raw"]
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    if gz:
                        self.send_header("Content-Encoding", "gzip")
                        self.send_header("Vary", "Accept-Encoding")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("X-Raw-Length", str(len(snap["raw"])))  # (the page's loading bar counts on it)
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(data)
                    return
                try:
                    data = engine.state()
                except Exception as e:
                    # Answer with the reason instead of dropping the connection, so the page
                    # can tell "the server had a hiccup" from "the server is gone".
                    log.exception("Dashboard state failed")
                    self._send(500, {"error": f"{type(e).__name__}: {e}"})
                    return
                self._send(200, data)
            else:
                self._send(404, {"error": "not found"})

        def _login(self):
            if not password:
                self._redirect("/")
                return
            client, now = self._client(), time.time()
            recent = [t for t in failures.get(client, []) if now - t < 600]
            failures[client] = recent
            if len(recent) >= MAX_FAILURES:
                self._login_page("יותר מדי ניסיונות. נסה שוב בעוד כמה דקות.", 429)
                return
            length = min(int(self.headers.get("Content-Length") or 0), 4096)
            form = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
            given = (form.get("password") or [""])[0]
            if not password_matches(given, password):
                recent.append(now)
                log.warning("Failed sign-in from %s", client)
                self._login_page("סיסמה שגויה.", 401)
                return
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            cookie = f"{COOKIE}={token}; Path=/; Max-Age={SESSION_DAYS * 86400}; HttpOnly; SameSite=Lax{secure}"
            self._redirect("/", headers=(("Set-Cookie", cookie),))

        def _do_post(self):
            if self.route == "/login":
                self._login()
                return
            if self.route == "/api/atlas/mentor/inbox":  # (a relay's, with its own key: no sign-in)
                self._mentor_inbox()
                return
            if self.route == "/api/atlas/mentor/heartbeat":  # (1.531: the relay phone's beat, with the inbox's key)
                self._mentor_heartbeat()
                return
            if self.route == "/m/act":  # (1.512: a mentor mail's button, by its own signed token: no sign-in)
                self._mentor_act()
                return
            if not self._guard():
                return
            # Browsers send Origin on cross-site POSTs; refuse those so another
            # website can't flip the Live switch through your browser.
            origin = self.headers.get("Origin")
            if origin and origin.split("://", 1)[-1] != self.headers.get("Host"):
                self._send(403, {"error": "cross-site request refused"})
                return
            if self.route == "/api/import":
                self._import()
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.route == "/api/live/arm":
                    engine.live.arm(bool(body.get("on")))
                elif self.route == "/api/live/settings":
                    engine.live.update_settings(
                        stake=float(body["stake"]) if body.get("stake") is not None else None,
                        daily_loss_limit=float(body["daily_loss_limit"])
                        if body.get("daily_loss_limit") is not None else None,
                    )
                elif self.route == "/api/live/stop":
                    engine.live.emergency_stop()
                    try:  # (the stop button stops every real order: the market maker's trial too, off till he switches it on)
                        tests = getattr(engine, "papertests", None)
                        if tests is not None:
                            tests.live_off("כפתור העצירה של הכסף האמיתי: ההוראות בוטלו והאסטרטגיה כבויה עד שתדליק אותה שוב")
                    except Exception as e:
                        log.warning("stop: the live makers: %s", e)
                elif self.route == "/api/notify/settings":
                    engine.notifier.update(email=body.get("email"), open=body.get("open"),
                                           close=body.get("close"), daily=body.get("daily"),
                                           problems=body.get("problems"), quiet=body.get("quiet"),
                                           quiet_from=body.get("quiet_from"), quiet_to=body.get("quiet_to"),
                                           quiet_problems=body.get("quiet_problems"),
                                           open_every=body.get("open_every"), close_every=body.get("close_every"),
                                           lab=body.get("lab"), open_live=body.get("open_live"),
                                           close_live=body.get("close_live"), open_every_live=body.get("open_every_live"),
                                           close_every_live=body.get("close_every_live"))
                    self._send(200, {"ok": True, "notify": engine.notifier.status()})
                    return
                elif self.route == "/api/mail/settings":
                    # (1.573: the mail center's four kinds, and the address)
                    if body.get("email") is not None:
                        engine.notifier.update(email=body.get("email"))
                    if engine.notifier.center is not None:
                        engine.notifier.center.update(body.get("changes") or {})
                    self._send(200, {"ok": True, "notify": engine.notifier.status()})
                    return
                elif self.route == "/api/notify/resend":
                    self._send(200, engine.notifier.resend(body.get("id"), body.get("kind")))
                    return
                elif self.route == "/api/notify/test":
                    try:
                        engine.notifier.send_test()
                    except Exception as e:
                        self._send(400, {"error": str(e)})
                        return
                    self._send(200, {"ok": True})
                    return
                elif self.route == "/api/mode":
                    engine.set_mode(bool(body.get("live")), confirmed=bool(body.get("confirmed")),
                                    keep_daily=bool(body.get("keep_daily")), approval=bool(body.get("approval")))
                    self._send(200, {"ok": True, "mode": engine.mode()})
                    return
                elif self.route == "/api/live/region":
                    try:
                        self._send(200, engine.live.check_region())
                    except Exception as e:
                        self._send(200, {"error": f"{type(e).__name__}: {e}"})
                    return
                elif self.route == "/api/wallet/check":
                    try:
                        result = engine.live.check_connection()
                    except Exception as e:
                        self._send(400, {"error": str(e)})
                        return
                    self._send(200, dict(result, ok=True))
                    return
                elif self.route == "/api/notify/summary":
                    try:
                        engine.notifier.send_summary_now()
                    except Exception as e:
                        self._send(400, {"error": str(e)})
                        return
                    self._send(200, {"ok": True})
                    return
                elif self.route == "/api/money":
                    engine.set_money(body.get("mode"), body.get("values") or {}, reset=bool(body.get("reset")))
                elif self.route == "/api/strategy/hide":
                    engine.hide_removed("live" if body.get("mode") == "live" else "sim",
                                        (str(body["asset"]), int(body["minutes"]), str(body["variant"])))
                elif self.route == "/api/strategy/ratio":
                    engine.set_strategy_ratio(body.get("mode"), str(body["asset"]), int(body["minutes"]), str(body["variant"]),
                                              None if body.get("ratio") is None else float(body["ratio"]))
                elif self.route == "/api/strategy/stake":
                    engine.set_strategy_stake(body.get("mode"), str(body["asset"]), int(body["minutes"]), str(body["variant"]),
                                              None if body.get("stake") is None else float(body["stake"]))
                elif self.route == "/api/take_over":
                    self._send(200, engine.take_over(str(body["asset"]), int(body["minutes"]), int(body["window_start"]),
                                                     body.get("ratio"), bool(body.get("copy"))))
                    return
                elif self.route == "/api/atlas/backtest":
                    self._send(200, engine.atlas.backtest(body.get("kinds"), body.get("mode", "system"), body.get("params")))
                    return
                elif self.route == "/api/room/restart":
                    self._send(200, engine.restart_room())
                    return
                elif self.route == "/api/atlas/alerts/clear":
                    self._send(200, {"ok": engine.atlas.clear_alerts()})
                    return
                elif self.route == "/api/atlas/reconnect":
                    rec = engine.atlas.reconnect()
                    threading.Timer(15, engine.atlas.ibkr_tick).start()  # (a look once the gateway had a moment)
                    self._send(200, rec)
                    return
                elif self.route == "/api/strategy/card_reset":
                    self._send(200, engine.set_card_since(str(body.get("mode")), str(body["asset"]), int(body["minutes"]),
                                                          str(body["variant"]), bool(body.get("fresh", True))))
                    return
                elif self.route == "/api/room/fill_first":
                    self._send(200, engine.set_fill_first(bool(body.get("on"))))
                    return
                elif self.route == "/api/room/cheap":
                    self._send(200, engine.set_cheap_room(bool(body.get("on"))))
                    return
                elif self.route == "/api/research/hide":
                    self._send(200, {"hidden": engine.hide_research(body.get("key"), bool(body.get("hidden", True)))})
                    return
                elif self.route == "/api/atlas/notes/seen":
                    self._send(200, engine.atlas.notes_seen())
                    return
                elif self.route == "/api/atlas/ibkr/send":
                    # (the owner's button: a waiting signal of the simulation to the IBKR account now, as it is)
                    try:
                        self._send(200, engine.atlas.send_now(str(body["strategy"]), str(body["symbol"])))
                    except ValueError as e:
                        self._send(400, {"error": str(e)})
                    return
                elif self.route in ("/api/atlas/ticket/analyze", "/api/atlas/ticket/order"):
                    # (the owner's trade ticket: the deep pass on a stock; his own trade, with its trailing stop)
                    try:
                        A = engine.atlas
                        if self.route.endswith("analyze"):
                            self._send(200, A.ticket_analyze(str(body.get("symbol") or ""), str(body.get("side") or "long"), bool(body.get("again")),
                                                             force=bool(body.get("force"))))
                        else:
                            self._send(200, A.ticket_order(str(body.get("symbol") or ""), str(body.get("side") or ""), body.get("qty"),
                                                           str(body.get("kind") or ""), body.get("price"), body.get("trail"),
                                                           body.get("take_profit"), bool(body.get("confirm"))))
                    except ValueError as e:
                        self._send(400, {"error": str(e)})
                    return
                elif self.route in ("/api/atlas/portbot/mode", "/api/atlas/portbot/capital", "/api/atlas/portbot/reset"):
                    # (the owner's: simulation or real money (by his confirmation only), the amount, a fresh simulation)
                    try:
                        B = engine.atlas.portbot
                        if self.route.endswith("mode"):
                            self._send(200, B.set_mode(str(body.get("mode") or ""), bool(body.get("confirm"))))
                        elif self.route.endswith("capital"):
                            self._send(200, B.set_capital(body.get("capital")))
                        else:
                            self._send(200, B.reset_sim())
                    except (ValueError, TypeError) as e:
                        self._send(400, {"error": str(e)})
                    return
                elif self.route == "/api/export/start":
                    # (the download made behind the page: the click starts it, the page shows its progress; 18.11.2026)
                    self._send(200, engine.export_start(str(body.get("what") or "light")))
                    return
                elif self.route == "/api/paper_tests/safe":
                    # (the owner's click, 27.11.2026: the safe way to real money "when there is proof that it's better";
                    # real money, by his confirmation only; and back)
                    if body.get("on") and not body.get("confirm"):
                        res = {"error": "שינוי בכסף אמיתי: רק באישור"}
                    else:
                        res = engine.papertests.safe_set(bool(body.get("on")))
                    self._send(400 if "error" in res else 200, res)
                elif self.route == "/api/paper_tests/catalyst":
                    # (the owner's dated event for the research card's catalyst guard, 29.11.2026: shadow only)
                    res = engine.papertests.rs_catalyst_add(str(body.get("q") or ""), str(body.get("when") or ""), str(body.get("what") or ""))
                    self._send(400 if "error" in res else 200, res)
                elif self.route == "/api/paper_tests/brain":
                    # (the owner's click, 28.11.2026: "a research card with a button that pushes the changes we learned";
                    # real money, by his confirmation only)
                    action = str(body.get("action") or "")
                    if action in ("push", "on") and not body.get("confirm"):
                        res = {"error": "שינוי בכסף אמיתי: רק באישור"}
                    else:
                        res = engine.papertests.brain_set(action)
                    self._send(400 if "error" in res else 200, res)
                elif self.route == "/api/paper_tests/improve":
                    # (the owner's click, 27.11.2026: "push and improve the existing strategy"; real money, by his
                    # confirmation only; and back as it was)
                    if body.get("on") and not body.get("confirm"):
                        res = {"error": "שינוי בכסף אמיתי: רק באישור"}
                    else:
                        res = engine.papertests.improve_set(bool(body.get("on")))
                    self._send(400 if "error" in res else 200, res)
                elif self.route == "/api/neon/set":
                    # (1.534: 💠 Neon's controls: the budget, the move to live by itself, the mode, the kill switch's reset;
                    #  real money by his confirmation only)
                    if (body.get("mode") == "live" or body.get("reset") or (body.get("budget") not in (None, "") and float(body.get("budget") or 0) > 0)) \
                            and not body.get("confirm"):
                        res = {"error": "שינוי בכסף אמיתי: רק באישור"}
                    else:
                        res = engine.papertests.arbx.neon_set(
                            budget=float(body["budget"]) if body.get("budget") not in (None, "") else None,
                            auto_live=body.get("auto_live"), mode=body.get("mode"), reset=bool(body.get("reset")))
                    self._send(400 if "error" in res else 200, res)
                elif self.route in ("/api/fairbot/config", "/api/fairbot/kill"):
                    # (1.535: FairBot's controls. Real money, or the kill switch's reset: only with his confirmation; the
                    #  kill switch itself: at once)
                    F = getattr(engine, "fairbot", None)
                    if F is None:
                        res = {"error": "FairBot לא רץ"}
                    elif self.route == "/api/fairbot/kill":
                        if body.get("reset") and not body.get("confirm"):
                            res = {"error": "איפוס המתג: רק באישור"}
                        else:
                            res = F.kill(reset=bool(body.get("reset")))
                    elif body.get("mode") == "live" and not body.get("confirm"):
                        res = {"error": "כסף אמיתי: רק באישור"}
                    else:
                        try:
                            bank = float(body["bankroll_usd"]) if body.get("bankroll_usd") not in (None, "") else None
                        except (TypeError, ValueError):
                            bank = None
                        try:
                            mq = int(body["max_quoted"]) if body.get("max_quoted") not in (None, "") else None
                        except (TypeError, ValueError):
                            mq = None
                        res = F.set_config(bankroll_usd=bank, mode=body.get("mode"), max_quoted=mq)
                    self._send(400 if "error" in res else 200, res)
                elif self.route == "/api/deribit/set":
                    # (the owner's control bar in the 🐸 tab: on/off, the stake, the budget; real money by his confirmation only)
                    if body.get("live") is True and not body.get("confirm"):
                        res = {"error": "כסף אמיתי רק באישור"}
                    else:
                        num = lambda k: float(body[k]) if body.get(k) not in (None, "") else None
                        res = engine.papertests.deribit.set(live=body.get("live"), stake=num("stake"), budget=num("budget"),
                                                            per_expiry=num("per_expiry"), per_hour=num("per_hour"),
                                                            take_pct=num("take_pct"))
                    self._send(400 if "error" in res else 200, res)
                elif self.route == "/api/deribit/sell":
                    # (1.558: one open real position sold now, by the owner's click in its row; the click is the confirmation)
                    if not body.get("confirm"):
                        res = {"error": "כסף אמיתי רק באישור"}
                    else:
                        lim = body.get("limit")  # (1.585: from the window: never under the price it showed)
                        lim = float(lim) if lim not in (None, "") else None
                        if lim is not None and not (0.0 < lim < 1.0):  # (a NaN or a nonsense floor: nothing sold)
                            res = {"error": "מחיר מינימום לא תקין"}
                        else:
                            res = engine.papertests.deribit.sell_now(int(body["id"]), limit=lim)
                    self._send(400 if "error" in res else 200, res)
                elif self.route == "/api/deribit/exit":
                    # (1.548: the early sale's push, after its shadow card's verdict; the owner's click is the confirmation)
                    rule = body.get("rule") or None
                    if rule is not None and not body.get("confirm"):
                        res = {"error": "כסף אמיתי רק באישור"}
                    else:
                        res = engine.papertests.deribit.exit_push(rule)
                    self._send(400 if "error" in res else 200, res)
                elif self.route in ("/api/paper_tests/winner", "/api/paper_tests/winner_set"):
                    # (the research zone: a research found made a strategy; its money, real money or not, removed; 17.11.2026)
                    T = engine.papertests
                    key = str(body.get("key") or "")
                    if self.route.endswith("/winner"):
                        res = T.create_winner(key, pilot=bool(body.get("pilot")))
                    elif body.get("live") is True and not body.get("confirm"):
                        res = {"error": "כסף אמיתי רק באישור"}
                    else:
                        res = T.winner_set(key, live=body.get("live"), stake=body.get("stake"), remove=bool(body.get("remove")),
                                           markets=body.get("markets"))
                    self._send(400 if "error" in res else 200, res)
                elif self.route in ("/api/live/approvals/check", "/api/live/approvals/grant"):
                    # (the owner's clicks: read them afresh; or grant what V2 needs, a transaction of his account, by his
                    # confirmation only)
                    try:
                        live = engine.live
                        if not live or not live.configured():
                            raise ValueError("הארנק של פולימרקט לא מחובר")
                        if self.route.endswith("check"):
                            self._send(200, live.approvals(fresh=True))
                        elif not body.get("confirm"):
                            raise ValueError("הרשאה מהחשבון שלך: רק באישור שלך")
                        else:
                            self._send(200, live.approve_v2())
                    except ValueError as e:
                        self._send(400, {"error": str(e)})
                    return
                elif self.route in ("/api/proof/start", "/api/proof/stop", "/api/proof/others_back"):
                    # (the owner's clicks on the proof test: real money by his confirmation only)
                    try:
                        which = str(body.get("which") or "a")
                        if self.route.endswith("start"):
                            self._send(200, engine.proof_start(bool(body.get("confirm")), bool(body.get("pause_others")), bool(body.get("fresh")), which))
                        else:
                            self._send(200, engine.proof_stop(which) if self.route.endswith("stop") else engine.proof_others_back())
                    except ValueError as e:
                        self._send(400, {"error": str(e)})
                    return
                elif self.route in ("/api/atlas/deep_review/start", "/api/atlas/deep_review/apply", "/api/deep_review/start"):
                    # (the owner's click: the deep review of the strategies; one suggestion of Atlas' applied)
                    try:
                        if self.route.endswith("apply"):
                            self._send(200, engine.atlas.deep_review_apply(int(body.get("i", -1))))
                        else:
                            self._send(200, (engine.atlas if "atlas" in self.route else engine).deep_review_start())
                    except (ValueError, TypeError) as e:
                        self._send(400, {"error": str(e)})
                    return
                elif self.route == "/api/atlas/ibkr/cancel":
                    # (the owner cancels an order of Atlas's still waiting at IBKR)
                    try:
                        self._send(200, engine.atlas.cancel_order(str(body.get("key") or "")))
                    except ValueError as e:
                        self._send(400, {"error": str(e)})
                    return
                elif self.route == "/api/atlas/ibkr/dismiss":
                    # (the owner removes a signal from real money's future trades, or puts it back)
                    self._send(200, engine.atlas.dismiss_signal(str(body.get("key") or ""), body.get("on", True) is not False))
                    return
                elif self.route == "/api/atlas/signal":
                    self._send(200, engine.atlas.decide_signal(str(body.get("key") or ""), bool(body.get("yes"))))
                    return
                elif self.route == "/api/atlas/settings":
                    self._send(200, engine.atlas.set_settings(body.get("changes") or {}))
                    return
                elif self.route == "/api/atlas/mail/settings":
                    self._send(200, engine.notifier.atlas_mail.update(body.get("changes") or {}))
                    return
                elif self.route == "/api/atlas/mail/test":
                    engine.notifier.atlas_mail.send_test()
                elif self.route == "/api/atlas/mail/daily":
                    engine.notifier.atlas_mail.send_daily_now("live" if body.get("mode") == "live" else "sim")
                elif self.route == "/api/atlas/mail/resend":
                    self._send(200, engine.notifier.atlas_mail.resend(str(body.get("id")), str(body.get("kind"))))
                    return
                elif self.route == "/api/atlas/trade/live":
                    self._send(200, engine.atlas.send_live(str(body.get("id"))))
                    return
                elif self.route == "/api/atlas/audit":
                    self._send(200, engine.atlas.run_audit())
                    return
                elif self.route == "/api/live/mirror":
                    self._send(200, engine.set_live_mirror(bool(body.get("on"))))
                    return
                elif self.route == "/api/refine/start":
                    self._send(200, engine.refine_start(str(body.get("asset") or ""), int(body.get("minutes") or 0), str(body.get("variant") or "")))
                    return
                elif self.route == "/api/refine/stop":
                    self._send(200, engine.refine_stop(str(body.get("id") or "")))
                    return
                elif self.route == "/api/refine/study":
                    wid = str(body.get("id") or "")
                    threading.Thread(target=engine.refine_study, args=(wid,), daemon=True, name="refine-now").start()
                    self._send(200, {"started": True})
                    return
                elif self.route == "/api/atlas/big4/brain":
                    self._send(200, {"started": engine.atlas.big4.brain_now()})
                    return
                elif self.route == "/api/atlas/radar/set":
                    self._send(200, engine.atlas.radar.set(symbols=body.get("symbols"), ext=body.get("ext")))
                    return
                elif self.route.startswith("/api/atlas/radar/"):
                    # (1.570: the watchlist's add and remove; the trading mode's orders, each checked in radar_trade.py.
                    #  A refusal, the radar's own checks' or IBKR's, comes back as 400 with why: the button says it)
                    R = engine.atlas.radar
                    T = R.trade
                    cs = dict(tf=str(body.get("tf") or "1m"), preset=str(body.get("preset") or "balanced"),
                              spring=bool(body.get("spring", True)))
                    sym = str(body.get("sym") or "")
                    # (1.605: the owner brain: what he did, its position as it stood before the action, written once the
                    #  action went through: a refused one never; never in its way)
                    B = getattr(R, "brain", None)
                    usym = sym.upper()
                    pend, now_b = [], time.time()
                    try:
                        if B is not None:
                            # (the trading mode's buttons: its radar trade; the semi table's: where the semi robot has it)
                            if self.route.startswith("/api/atlas/radar/trade/"):
                                where = "trade"
                            else:
                                where = "sim" if R.semi._where(usym) == "SIM" else "trade"
                            leg_tp = str(body.get("leg")) == "tp"
                            ev = {"/api/atlas/radar/semi/add": "MANUAL_ADD", "/api/atlas/radar/trade/add": "MANUAL_ADD",
                                  "/api/atlas/radar/semi/close": "MANUAL_CLOSE", "/api/atlas/radar/trade/close": "MANUAL_CLOSE",
                                  "/api/atlas/radar/semi/move": "DRAG_TP" if leg_tp else "DRAG_SL",
                                  "/api/atlas/radar/trade/move": "DRAG_TP" if leg_tp else "DRAG_SL",
                                  "/api/atlas/radar/trade/move_floor": "DRAG_SL"}.get(self.route)
                            if ev:
                                pos = B.position(usym, where)
                                if pos:
                                    ctx = {"exit_reason": "manual"} if ev == "MANUAL_CLOSE" else {}
                                    if ev in ("DRAG_SL", "DRAG_TP"):
                                        ctx = {"old_px": None if leg_tp else pos.get("stop"), "new_px": body.get("price")}
                                    pend.append(B.snap(ev, usym, now_b, pos, **ctx))
                            elif self.route == "/api/atlas/radar/semi/disarm_all":
                                pend += [("DISARM", a_sym) for a_sym in list(getattr(R.semi, "armed", {}) or {})]
                    except Exception as e:
                        log.warning("Owner brain: %s: %s", self.route, e)
                    try:
                        if self.route == "/api/atlas/radar/add":
                            got = R.add(sym)
                        elif self.route == "/api/atlas/radar/remove":
                            got = R.remove(sym, confirm=bool(body.get("confirm")))
                        elif self.route == "/api/atlas/radar/trade/enter":
                            got = T.enter(sym, str(body.get("side") or ""), body.get("sizing") or {},
                                          str(body.get("stop_kind") or "trail"), body.get("stop_pct") or 2, body.get("tp_pct"),
                                          stop_floor=body.get("stop_floor"), **cs)
                        elif self.route == "/api/atlas/radar/trade/add":
                            got = T.add(sym, body.get("sizing") or {}, **cs)
                        elif self.route == "/api/atlas/radar/trade/close":
                            got = T.close(sym, **cs)
                        elif self.route == "/api/atlas/radar/trade/floor":  # (1.576: reads only, for the confirm)
                            got = T.floor(sym, **cs)
                        elif self.route == "/api/atlas/radar/trade/move_floor":
                            got = T.move_floor(sym, body.get("ts"), **cs)
                        elif self.route == "/api/atlas/radar/trade/move":
                            got = T.move(sym, str(body.get("leg") or ""), body.get("price"))
                        elif self.route == "/api/atlas/radar/trade/tp":
                            got = T.add_tp(sym, body.get("pct"))
                        elif self.route == "/api/atlas/radar/trade/tp_cancel":
                            got = T.cancel_tp(sym)
                        elif self.route == "/api/atlas/radar/trade/forget":
                            got = T.forget(sym)
                        elif self.route == "/api/atlas/radar/trade/settings":
                            got = T.set(unit=body.get("unit"), cap=body.get("cap"), on=body.get("on"), confirm=body.get("confirm"),
                                        fast_move=body.get("fast_move"), fast_confirm=bool(body.get("fast_confirm")))
                        # (1.591: the semi-automatic mode; LIVE only with the owner's confirm, radar_semi.py)
                        elif self.route == "/api/atlas/radar/semi/set":
                            got = R.semi.set(**{k: body.get(k) for k in R.semi.KEYS})
                        elif self.route == "/api/atlas/radar/semi/mode":
                            got = R.semi.set_mode(str(body.get("mode") or ""), confirm=bool(body.get("confirm")))
                        elif self.route == "/api/atlas/radar/semi/arm":
                            got = R.semi.arm(sym, bool(body.get("on")))
                        elif self.route == "/api/atlas/radar/semi/take":  # (1.598: the flame / the blinking mark clicked)
                            got = R.semi.take(sym, body.get("ts"), str(body.get("side") or ""), expect=body.get("mode"))
                        elif self.route == "/api/atlas/radar/semi/disarm_all":
                            got = R.semi.disarm_all("הבעלים")
                        elif self.route == "/api/atlas/radar/semi/add":
                            got = R.semi.add(sym, expect=body.get("mode"))
                        elif self.route == "/api/atlas/radar/semi/close":
                            got = R.semi.close(sym, expect=body.get("mode"))
                        elif self.route == "/api/atlas/radar/semi/move":  # (1.595: a line dragged on the grid's chart)
                            got = R.semi.move(sym, str(body.get("leg") or ""), body.get("price"), expect=body.get("mode"))
                        else:
                            self._send(404, {"error": "not found"})
                            return
                        try:  # (1.605: the owner brain, after the action went through)
                            for x in pend:
                                if isinstance(x, tuple):  # (("DISARM", sym))
                                    B.arm(x[1], False, ts=now_b)
                                elif x:
                                    if x["ctx"].get("new_px") is None and isinstance(got, dict) and got.get("price") is not None:
                                        if x["event_type"] in ("DRAG_SL", "DRAG_TP"):
                                            x["ctx"]["new_px"] = got.get("price")
                                    B.commit(x)
                            if B is not None and self.route == "/api/atlas/radar/semi/arm":
                                B.arm(usym, bool(body.get("on")))
                            elif B is not None and self.route == "/api/atlas/radar/trade/enter":
                                B.entry(usym, "trade_mode", B.position(usym, "trade"), via="trade_mode")
                        except Exception as e:
                            log.warning("Owner brain: %s: %s", self.route, e)
                        self._send(200, got)
                    except Exception as e:
                        for x in pend:  # (refused: nothing he did, his close never sent)
                            if isinstance(x, dict):
                                B.drop(x)
                        log.warning("Radar %s %s: %s", self.route, sym, e)
                        self._send(400, {"error": str(e)[:400]})
                    return
                elif self.route == "/api/atlas/big4/set":
                    self._send(200, engine.atlas.big4.set(mode=body.get("mode"), size=body.get("size"), confirm=bool(body.get("confirm"))))
                    return
                elif self.route == "/api/atlas/lane":
                    self._send(200, engine.atlas.set_lane(str(body.get("mode") or ""), str(body.get("kind") or ""),
                                                          str(body.get("state") or ""), bool(body.get("confirm_live"))))
                    return
                elif self.route == "/api/atlas/mentor/text":  # (the owner's paste box: a message, read or traded)
                    text = str(body.get("text") or "")
                    if body.get("dry"):
                        from .mentor import describe, parse
                        p = parse(text)
                        self._send(200, {**p, "what": describe(p)})
                    else:
                        self._send(200, engine.atlas.mentor.receive(text, None, "paste"))
                    return
                elif self.route == "/api/atlas/mentor/image":
                    # (1.590, the owner: a screenshot of his messages, read into their text; each shown with what the
                    #  system understands, sent only by the owner's click through /api/atlas/mentor/text: never here)
                    from . import mentor_image
                    try:
                        msgs = mentor_image.read(str(body.get("image") or ""))
                    except ValueError as e:
                        self._send(400, {"error": str(e)})
                        return
                    except Exception as e:
                        self._send(502, {"error": f"קריאת התמונה נכשלה: {type(e).__name__}"})
                        return
                    gold = engine.atlas.settings().get("mentor_gold_off", True)
                    try:
                        M = engine.atlas.mentor
                        with M.lock:
                            ctx = M._one_open(M._state(), time.time())
                    except Exception:
                        ctx = None
                    self._send(200, {"messages": mentor_image.preview(msgs, gold, ctx)})
                    return
                elif self.route == "/api/atlas/mentor/video/paste":  # (1.517: a video's transcript the owner copied; information only)
                    self._send(200, engine.atlas.videos.paste(str(body.get("link") or ""), str(body.get("text") or "")))
                    return
                elif self.route == "/api/atlas/mentor/multi/label":  # (1.530: the owner's label of the splitter's WOULD)
                    lab = body.get("label")
                    self._send(200, engine.atlas.mentor.multi.label(str(body.get("id") or ""), lab and str(lab)))
                    return
                elif self.route == "/api/atlas/mentor/video/check":  # (1.517: the owner's ✓ / ✗ on an item, for the card)
                    ok = body.get("ok")
                    self._send(200, engine.atlas.videos.check(str(body.get("id") or ""), int(body.get("i") or 0),
                                                              None if ok is None else ok in (True, 1, "1", "true")))
                    return
                elif self.route == "/api/atlas/mentor/decide":
                    self._send(200, engine.atlas.mentor.decide(str(body.get("id") or ""), bool(body.get("yes")), body.get("size"),
                                                               choice=body.get("choice") and str(body["choice"])))
                    return
                elif self.route == "/api/atlas/live/test":
                    self._send(200, engine.atlas.test_round_trip(str(body.get("symbol") or "META"), wait=False))
                    return
                elif self.route == "/api/atlas/live/stop":
                    self._send(200, engine.atlas.set_stop(str(body.get("symbol") or "").upper(), str(body.get("kind")), body.get("pct")))
                    return
                elif self.route == "/api/atlas/live/tighten":
                    self._send(200, engine.atlas.tighten_stop(str(body.get("symbol") or "").upper(), body.get("stop"), book=body.get("book") or None))
                    return
                elif self.route == "/api/atlas/live/close":
                    self._send(200, engine.atlas.close_live(str(body.get("symbol") or "").upper()))
                    return
                elif self.route == "/api/atlas/live/add":
                    self._send(200, engine.atlas.add_live(str(body.get("symbol") or "").upper(), body.get("pct"), book=body.get("book") or None))
                    return
                elif self.route == "/api/atlas/trade/add":
                    self._send(200, engine.atlas.add_to(str(body.get("id")), body.get("pct")))
                    return
                elif self.route == "/api/atlas/paper/reset":
                    engine.atlas.paper_reset()
                elif self.route == "/api/atlas/review":
                    with engine.equities.lock:
                        prepared = engine.equities.prepared
                    out = engine.atlas.daily_review(equity_picture(prepared), force=True)
                    self._send(200, out or {"error": engine.atlas.status.get("review_error") or "אין עדיין סימולציה"})
                    return
                elif self.route == "/api/eq/backtest":
                    self._send(200, engine.equities.backtest(str(body.get("strategy")), body.get("params") or {}))
                    return
                elif self.route == "/api/eq/refresh":
                    if not engine.equities.status["running"]:
                        threading.Thread(target=engine.equities.refresh, daemon=True, name="eq-refresh").start()
                elif self.route == "/api/uniform_stake":
                    engine.set_uniform_stake(str(body.get("mode")), bool(body.get("on")))
                elif self.route == "/api/price_groups":
                    self._send(200, engine.price_groups(body.get("mode"), body.get("by") or "price"))
                    return
                elif self.route == "/api/strategy/diff":
                    self._send(200, engine.strategy_diff(body.get("mode"), str(body["asset"]), int(body["minutes"]), str(body["variant"]),
                                                            body.get("against") or "lab"))
                    return
                elif self.route == "/api/approve/check":
                    self._send(200, engine.approve_check(body.get("items")))
                    return
                elif self.route == "/api/approve/auto":
                    self._send(200, {"auto_copy": engine.set_auto_copy(str(body["asset"]), int(body["minutes"]), int(body["window_start"]),
                                                                       body.get("variant"), bool(body.get("on")))})
                    return
                elif self.route == "/api/approve":
                    self._send(200, engine.approve_real(str(body["asset"]), int(body["minutes"]), int(body["window_start"]),
                                                        str(body["variant"]), body.get("side"), body.get("price"), body.get("legs")))
                    return
                elif self.route in ("/api/close/quote", "/api/close"):
                    fn = engine.close_quote if self.route.endswith("quote") else engine.close_round
                    self._send(200, fn(body.get("mode"), str(body["asset"]), int(body["minutes"]), int(body["window_start"])))
                    return
                elif self.route == "/api/manual/quote":
                    self._send(200, engine.manual_quote(body.get("mode"), str(body["asset"]), int(body["minutes"]),
                                                        int(body["window_start"])))
                    return
                elif self.route == "/api/manual/pair":
                    # A pair that betters a locked round: a share of each side for less than a dollar.
                    done = engine.manual_pair(body.get("mode"), str(body["asset"]), int(body["minutes"]),
                                              int(body["window_start"]), body.get("up_amount"), body.get("down_amount"),
                                              first=str(body.get("first") or "up"), safe=body.get("safe", True) is not False)
                    self._send(200, dict(done, ok=True))
                    return
                elif self.route == "/api/manual":
                    # The owner's own entry into a running round, from its card (simulation or real money).
                    done = engine.manual_add(body.get("mode"), str(body["asset"]), int(body["minutes"]),
                                             int(body["window_start"]), str(body.get("side")), body.get("amount"),
                                             lock=bool(body.get("lock")))
                    self._send(200, dict(done, ok=True))
                    return
                elif self.route == "/api/count_since":
                    engine.set_count_since(body.get("area"), bool(body.get("fresh")))
                elif self.route == "/api/max_rules":
                    engine.set_max_rules(body.get("n"))
                elif self.route == "/api/rr_auto":
                    engine.set_rr_auto(body.get("mode"), bool(body.get("on")))
                elif self.route == "/api/lab_exact":
                    engine.set_lab_exact(body.get("mode"), bool(body.get("on")))
                elif self.route == "/api/lab/times":
                    engine.set_lab_times(body.get("picked"))
                elif self.route == "/api/lock_guard":
                    engine.set_guard(on=body.get("on"), cents=body.get("cents"), scope=body.get("scope"),
                                     max_buy=body.get("max_buy"), confirmed=bool(body.get("confirmed")))
                elif self.route == "/api/final/candidate":
                    engine.install_candidate()
                elif self.route == "/api/final/apply":
                    if not body.get("confirmed"):
                        raise ValueError("צריך אישור")
                    engine.apply_final()
                elif self.route == "/api/room/fill_cap":
                    engine.set_fill_cap(body["cents"])
                elif self.route == "/api/lab/mirror":
                    engine.set_lab_mirror(body["on"] if "on" in body else None, body["all"] if "all" in body else None,
                                          bool(body.get("confirmed")))
                elif self.route == "/api/lab/focus":
                    engine.set_lab_focus(bool(body.get("on")))
                elif self.route == "/api/lab/closed":
                    engine.set_lab_closed(bool(body.get("on")))
                elif self.route == "/api/clean/run":
                    engine.clean_now(then_shrink=bool(body.get("then_shrink")))
                elif self.route == "/api/clean/shrink":
                    engine.shrink_now()
                elif self.route == "/api/lab/auto_candidates":
                    engine.set_auto_candidates(bool(body.get("on")))
                elif self.route == "/api/lab/auto_push":
                    engine.set_auto_push(bool(body.get("on")), "live" if body.get("mode") == "live" else "sim")
                elif self.route == "/api/strategy/push":
                    mode = "live" if body.get("mode") == "live" else "sim"
                    if body.get("recommended"):
                        changes = [(c["asset"], c["minutes"], c["variant"]) for c in engine.recommendation(mode)["changes"]]
                    else:
                        changes = [(str(a), int(m), str(v)) for a, m, v in body["changes"]]
                    engine.push(changes, mode=mode, replace=bool(body.get("replace")),
                                allow_unproven=bool(body.get("allow_unproven")))
                    self._send(200, {"ok": True})
                    return
                elif self.route == "/api/stocks/push":
                    engine.push_stocks(str(body["variant"]))
                    self._send(200, {"ok": True})
                    return
                elif self.route == "/api/stocks/remove":
                    engine.remove_stocks()
                    self._send(200, {"ok": True})
                    return
                elif self.route in ("/api/trading/sim", "/api/trading/live"):
                    if not body.get("confirmed"):
                        raise ValueError("צריך אישור")
                    engine.save_trading(self.route.rsplit("/", 1)[1], body)
                    self._send(200, {"ok": True})
                    return
                elif self.route == "/api/sim/strategies":
                    if not body.get("confirmed"):
                        raise ValueError("צריך אישור")
                    engine.set_sim_strategies(bool(body.get("crypto")), bool(body.get("stocks")),
                                              str(body["stocks_variant"]) if body.get("stocks_variant") else None)
                    if "stake" in body or "daily_loss" in body or "max_open" in body:
                        engine.set_sim_limits(body.get("stake"), body.get("daily_loss") or 0,
                                              body.get("max_open") or {"crypto": 0, "stocks": 0})
                    self._send(200, {"ok": True})
                    return
                elif self.route == "/api/live/strategies":
                    if not body.get("confirmed"):
                        raise ValueError("צריך אישור")
                    if body.get("stocks_variant"):
                        engine.push_stocks(str(body["stocks_variant"]))
                    # Real money mirrors the simulation: what goes live also runs there.
                    on = engine.sim_strategies()
                    engine.set_sim_strategies(on["crypto"] or bool(body.get("crypto")),
                                              on["stocks"] or bool(body.get("stocks")))
                    engine.live.set_strategy("crypto", bool(body.get("crypto")), confirmed=True)
                    engine.live.set_strategy("stocks", bool(body.get("stocks")), confirmed=True)
                    self._send(200, {"ok": True})
                    return
                elif self.route == "/api/live/strategy":
                    engine.live.set_strategy(str(body["name"]), bool(body.get("on")), confirmed=bool(body.get("confirmed")))
                    self._send(200, {"ok": True})
                    return
                elif self.route == "/api/strategy/pause":
                    engine.pause_strategy(str(body["asset"]), int(body["minutes"]), str(body["variant"]),
                                          "live" if body.get("mode") == "live" else "sim", bool(body.get("paused", True)))
                elif self.route == "/api/strategy/restore_base":
                    engine.restore_base("live" if body.get("mode") == "live" else "sim")
                elif self.route == "/api/strategy/star":
                    engine.set_star(str(body["asset"]), int(body["minutes"]), str(body["variant"]), bool(body.get("on")))
                elif self.route == "/api/strategy/name":
                    engine.set_strategy_name(str(body["asset"]), int(body["minutes"]), str(body["variant"]), body.get("name"))
                elif self.route == "/api/strategy/remove":
                    engine.remove_strategy(str(body["asset"]), int(body["minutes"]), str(body["variant"]),
                                           "live" if body.get("mode") == "live" else "sim")
                elif self.route == "/api/strategy/put_back":
                    engine.put_back_strategy(str(body["asset"]), int(body["minutes"]), str(body["variant"]),
                                             "live" if body.get("mode") == "live" else "sim")
                elif self.route == "/api/strategy/undelete":
                    engine.undelete_strategy(str(body["asset"]), int(body["minutes"]), str(body["variant"]))
                elif self.route == "/api/strategy/delete":
                    engine.delete_strategy(str(body["asset"]), int(body["minutes"]), str(body["variant"]))
                elif self.route == "/api/strategy/rollback":
                    engine.rollback(int(body["id"]), "live" if body.get("mode") == "live" else "sim")
                    self._send(200, {"ok": True})
                    return
                elif self.route == "/api/main/promote":
                    engine.promote(str(body["asset"]), int(body["minutes"]), str(body["variant"]),
                                   "live" if body.get("mode") == "live" else "sim")
                    self._send(200, {"ok": True})
                    return
                elif self.route == "/api/costs/settings":
                    engine.set_operating_costs(body["hosting"])
                    self._send(200, {"ok": True})
                    return
                elif self.route == "/api/main/demote":
                    engine.demote(str(body["asset"]), int(body["minutes"]))
                    self._send(200, {"ok": True})
                    return
                elif self.route == "/api/lab/research":
                    engine.start_research()
                    self._send(200, {"ok": True})
                    return
                else:
                    self._send(404, {"error": "not found"})
                    return
                self._send(200, {"ok": True, "live": engine.live.status()})
            except (ValueError, KeyError, TypeError) as e:
                self._send(400, {"error": str(e)})

    return Handler


def serve(engine, host, port, password=None):
    server = ThreadingHTTPServer((host, port), make_handler(engine, password))
    log.info("Dashboard: http://%s:%d", "localhost" if host in ("127.0.0.1", "0.0.0.0") else host, port)
    server.serve_forever()
