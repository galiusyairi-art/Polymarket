"""(1.546, the owner: "the Deribit and Neon tabs take ages to load") A read for a tab on its own read-only SQLite connection,
never behind the research zone's shared lock: 1.545's measurement found the research card's rebuild holding that lock 9-30 s
at a time, every tab request waiting behind it. A read sees what was committed; a write still goes through the shared
connection and its lock."""

import os
import sqlite3
import threading


class ReadSide:
    def __init__(self, path, db, lock):
        self.path, self.db, self.lock = path, db, lock
        self._ro = None
        self._mine = threading.Lock()

    def __call__(self, sql, args=()):
        p = self.path
        if p and p != ":memory:" and os.path.exists(p):
            with self._mine:
                try:
                    if self._ro is None:
                        self._ro = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5, check_same_thread=False)
                    return self._ro.execute(sql, args).fetchall()
                except sqlite3.Error:
                    self._ro = None  # (busy, or a fresh file: the shared connection this once)
        with self.lock:
            return self.db.execute(sql, args).fetchall()
