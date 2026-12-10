"""(1.545, the owner: "the Deribit and Neon tabs take ages to load") A re-entrant lock that keeps its long holds and long
waits, read only, for the research API's ?view=perf: which thread held a shared lock, from which line, for how long, and
who waited behind it. Nothing else changes: it is a plain threading.RLock underneath."""

import collections
import sys
import threading
import time

SLOW = 0.5  # s: a hold or a wait at least this long is kept
EVENTS = collections.deque(maxlen=2000)  # (ts, lock, "hold" | "wait", ms, thread, where)
_HERE = __file__


def _site():
    f = sys._getframe(1)
    while f is not None and f.f_code.co_filename == _HERE:
        f = f.f_back
    if f is None:
        return "?"
    return f"{f.f_code.co_filename.rsplit('/', 1)[-1]}:{f.f_lineno} {f.f_code.co_name}"


class TimedLock:
    def __init__(self, name):
        self.name = name
        self._l = threading.RLock()
        self._held = {}  # thread ident -> [depth, t0, where]

    def acquire(self, blocking=True, timeout=-1):
        t0 = time.perf_counter()
        ok = self._l.acquire(blocking, timeout)
        if ok:
            me = threading.get_ident()
            h = self._held.get(me)
            if h:
                h[0] += 1
            else:
                now = time.perf_counter()
                where = _site()
                self._held[me] = [1, now, where]
                if now - t0 >= SLOW:
                    EVENTS.append((time.time(), self.name, "wait", (now - t0) * 1000, threading.current_thread().name, where))
        return ok

    def release(self):
        me = threading.get_ident()
        h = self._held.get(me)
        if h:
            h[0] -= 1
            if h[0] <= 0:
                del self._held[me]
                held = time.perf_counter() - h[1]
                if held >= SLOW:
                    EVENTS.append((time.time(), self.name, "hold", held * 1000, threading.current_thread().name, h[2]))
        self._l.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()
        return False


def view(now=None, since=3600):
    """The last hour's long holds and waits: by (lock, kind, thread, where) with n, total and max ms; the 30 longest."""
    now = now or time.time()
    rows = [x for x in list(EVENTS) if now - x[0] <= since]
    by = {}
    for ts, lock, kind, ms, thread, where in rows:
        g = by.setdefault((lock, kind, thread, where), {"n": 0, "total_ms": 0.0, "max_ms": 0.0})
        g["n"] += 1
        g["total_ms"] += ms
        g["max_ms"] = max(g["max_ms"], ms)
    groups = [{"lock": k[0], "kind": k[1], "thread": k[2], "where": k[3], "n": v["n"], "total_ms": round(v["total_ms"]),
               "max_ms": round(v["max_ms"])} for k, v in by.items()]
    groups.sort(key=lambda g: -g["total_ms"])
    top = sorted(rows, key=lambda x: -x[3])[:30]
    return {"slow_s": SLOW, "groups": groups[:40],
            "longest": [{"ts": x[0], "lock": x[1], "kind": x[2], "ms": round(x[3]), "thread": x[4], "where": x[5]} for x in top]}
