"""The mentor's mirror book (1.527, stage 2: SHADOW, it decides nothing live).

His lots, per instrument and side, from his messages alone: his entries (a template, an add, "מחזיר", a quick line), his
pending orders (a trigger, a limit, "מעל / פריצה") and their fills at his price, his half, his closes (all, the last, the
first N, N of them, the long, the short, the one that went in on a trigger, yesterday's, last week's, in profit), his flip,
his stops moved (by lot) and his stop reached. Each of our records carries his message's id ("signal"), so for each new
message of his the book says what it WOULD do to our lots, and the live path's own record says what it DID: both are kept,
side by side, and counted. Never an order, never a change to the live path: a card on the mentor's tab, and the rule to
ask the owner to switch it on (GO_MSGS trading messages of his, no risk-adding disagreement).

Risk-adding (the book against the live path): the book would open / arm where the live path didn't, or would keep a lot of
ours the live path closed. The other way (the book closes more, or the live path opened what the book wouldn't) is the
book being the safer one: counted apart.
"""
import logging
import threading
import time


log = logging.getLogger("polybot")


def under0(rec, ysym=None):
    """(1.527) mentor.under0: a kept underlying's price on his basis."""
    from .mentor import under0 as f
    return f(rec, ysym)


TRADING = ("enter", "flip", "exit", "reduce", "stop", "cancel", "tp", "move_trigger")
FINAL = ("done", "skipped", "error", "expired", "cancelled", "superseded", "declined", "off", "unclear", "info",
         "unsupported", "ignored")


class Book:
    KEY = "mentor_book"
    GO_MSGS = 30  # trading messages of his seen live before the book may be offered to the owner
    ROWS = 300  # rows kept
    LOT_DAYS = 10  # a lot of his with no word of his on it this long is dropped (his stop may have taken it silently)

    def __init__(self, mentor):
        self.m = mentor
        self.a = mentor.a
        self.lock = threading.Lock()

    # ---------- state ----------
    def _state(self):
        st = self.a._get(self.KEY, None) or {}
        st.setdefault("lots", {})
        st.setdefault("rows", [])
        st.setdefault("exits", {})  # (his exits at his price, waiting for it)
        return st

    def _save(self, st):
        st["rows"] = st["rows"][-self.ROWS:]
        if len(st["lots"]) > 500:
            done = sorted((k for k, x in st["lots"].items() if x["status"] not in ("open", "pending")),
                          key=lambda k: st["lots"][k]["ts"])
            for k in done[:len(st["lots"]) - 500]:
                st["lots"].pop(k)
        self.a._set(self.KEY, st)

    @staticmethod
    def inst(p):
        return p.get("underlying") or p.get("symbol")

    def instruments(self):
        st = self._state()
        return {x["inst"] for x in st["lots"].values() if x["status"] in ("open", "pending")}

    def _open(self, st, inst, side=None, status=("open",)):
        return sorted([x for x in st["lots"].values() if x["inst"] == inst and x["status"] in status
                       and (not side or x["side"] == side)], key=lambda x: x["ts"])

    # ---------- his price ----------
    def _his_now(self, lot_or_sig, now):
        """His price now in an instrument (a proxy's underlying on his basis; a stock's own), fresh, or None."""
        x = lot_or_sig
        try:
            return self.m._trigger_price({"asset": x.get("asset"), "under_symbol": x.get("under_symbol"),
                                          "symbol": x.get("symbol")}, now)
        except Exception:
            return None

    # ---------- one message ----------
    def observe(self, sig, now=None, seeding=False):
        """A message of his, as the live path read it (sig: parse()'s fields, its id, its ts): applied to the book, its
        WOULD kept beside what the live path DID (filled in when the live signal is settled)."""
        now = now or sig.get("ts") or time.time()
        if not seeding and not self._state().get("seeded"):
            self.seed(now, skip=sig["id"])  # (once: his messages before this one, so his lots are there)
        with self.lock:
            st = self._state()
            if any(r["id"] == sig["id"] for r in st["rows"]):
                return None
            would = self.apply(st, sig, now)
            row = {"id": sig["id"], "ts": sig.get("ts") or now, "text": (sig.get("text") or "")[:300], "kind": sig.get("kind"),
                   "symbol": sig.get("symbol"), "would": would, "did": None, "agree": None, "risk": False,
                   "seeded": bool(seeding), "trading": sig.get("kind") in TRADING}
            st["rows"].append(row)
            self._save(st)
        return row

    def _lot_new(self, st, sig, now, side, trigger=None):
        lot = {"id": sig["id"], "inst": self.inst(sig), "symbol": sig.get("symbol"), "asset": sig.get("asset"),
               "under_symbol": sig.get("under_symbol"), "side": side, "ts": sig.get("ts") or now,
               "status": "pending" if trigger else "open", "left": 1.0, "via_trigger": bool(trigger), "add": bool(sig.get("add")),
               "level": trigger and trigger["price"], "dir": trigger and trigger["dir"], "candle": trigger and trigger.get("candle"),
               "expires": self.m.day_end(sig.get("ts") or now) if trigger else None,
               "entry": (trigger["price"] if trigger else under0(sig.get("ref"), sig.get("under_symbol"))),
               "stop": sig.get("stop"), "stop_pts": sig.get("stop_pts"), "tp": sig.get("tp"), "closed_by": None}
        st["lots"][sig["id"]] = lot
        return lot

    def _pick(self, st, sig, now):
        """His lots his exit / reduce names (the live path's own rules, mentor._select: 1.532); None: not read exactly
        (nothing done)."""
        sc = dict(sig.get("scope") or {"which": "all"})
        side = sc.get("side") or (sig.get("side") if sig.get("side_said") else None)
        lots = self._open(st, self.inst(sig), side)
        if sc.get("in_profit") or sc.get("losers"):
            keep = []
            for x in lots:
                p, e = self._his_now(x, now), x.get("entry")
                if p is None or e is None:
                    continue  # (not known: never closed on a guess)
                k = -1 if x["side"] == "short" else 1
                if ((p - e) * k > 0) == bool(sc.get("in_profit")):
                    keep.append(x)
            lots = keep
        if sig.get("stopped"):
            sc["which"] = "last"
        lots, why = self.m._select(lots, sc, now, lambda x: x.get("via_trigger"), lambda x: x.get("add"))
        return None if why else lots

    def _ours(self, lot_ids):
        """Our records of his lots (in, or on their way in), by his message's id: {key: record}."""
        S = self.a.settings()
        mode = S.get("ibkr_mode", "paper")
        ids = set(lot_ids)
        return {o["key"]: o for o in self.a._get("ibkr", {"orders": {}})["orders"].values()
                if o.get("strategy") == "mentor" and o.get("signal") in ids and o["status"] in ("sent", "open")
                and o.get("mode", "paper") == mode and not o.get("exit_sent")}

    def apply(self, st, sig, now):
        """What his message does to his book, and so what the book would do to our lots: {"open": [his lot ids opened or
        armed], "close": {our key: part}, "closed_his": [his lot ids], "stop": [our keys], "cancel": [his pending lots],
        "tighten": bool, "said": a line}."""
        k = sig.get("kind")
        w = {"open": [], "close": {}, "closed_his": [], "stop": [], "cancel": [], "tighten": False, "said": ""}
        inst = self.inst(sig)
        if k in ("enter", "flip") and inst:
            if k == "flip":
                other = "long" if sig.get("side") == "short" else "short"
                for x in self._open(st, inst, other):
                    x.update(status="closed", closed_by=sig["id"], closed_at=now)
                    w["closed_his"].append(x["id"])
                    w["close"].update({key: 1.0 for key in self._ours([x["id"]])})
                for x in self._open(st, inst, other, ("pending",)):
                    x.update(status="cancelled", closed_by=sig["id"])
                    w["cancel"].append(x["id"])
            lot = self._lot_new(st, sig, now, sig.get("side") or "long", sig.get("trigger"))
            w["open"].append(lot["id"])
            w["said"] = ("עסקה ממתינה למחיר שלו" if lot["status"] == "pending" else "עסקה חדשה שלו")
        elif k in ("exit", "reduce") and inst:
            if sig.get("trigger"):
                st["exits"][sig["id"]] = {"sig": {x: sig.get(x) for x in ("id", "kind", "scope", "side", "side_said", "part",
                                                                         "stopped", "underlying", "symbol", "asset",
                                                                         "under_symbol", "trigger", "ts")},
                                          "ts": now}
                w["said"] = "יציאה שלו במחיר שלו: ממתינה"
                return w
            self._exit(st, sig, now, w)
        elif k == "cancel" and inst:
            side = sig.get("side") if sig.get("side_said") else None
            pend = self._open(st, inst, side, ("pending",))
            if sig.get("prev"):
                pend = pend[-1:]
            for x in pend:
                x.update(status="cancelled", closed_by=sig["id"])
                w["cancel"].append(x["id"])
            w["said"] = f"{len(pend)} ממתינות שלו בוטלו" if pend else "אין ממתינה שלו לבטל"
        elif k == "stop" and inst:
            mv = sig.get("move") or {}
            sc = dict(sig.get("scope") or {})
            side = sc.get("side") or (sig.get("side") if sig.get("side_said") else None)
            if mv.get("which") == "last" and (sc.get("which") or "all") == "all":
                sc["which"] = "last"
            # (1.532: his lots it names by the live path's own rules, mentor._select)
            lots, why = self.m._select(self._open(st, inst, side), sc, now, lambda x: x.get("via_trigger"),
                                       lambda x: x.get("add"))
            if why:
                w.update(unclear=True, said="לא ברור באילו עסקאות שלו: לא נעשה כלום")
                return w
            w["stop_his"] = [x["id"] for x in lots]
            for x in lots:
                kk = -1 if x["side"] == "short" else 1
                if mv.get("level"):
                    x["stop"] = float(mv["level"])
                elif x.get("entry") is not None:
                    d, pts = mv.get("dir"), float(mv.get("pts") or 0)
                    sgn = 1 if d == "above" else -1 if d == "below" else kk if d == "profit" else -kk if (d == "loss" or pts) else 0
                    x["stop"] = x["entry"] + sgn * pts
            w["stop"] = list(self._ours([x["id"] for x in lots]))
            w["said"] = f"סטופ הוזז ב-{len(lots)} עסקאות שלו"
        elif k == "tp" and inst:
            for x in self._open(st, inst):
                x["tp"] = None if sig.get("tp_off") else sig.get("tp_to")
            w["said"] = "יעד עודכן"
        elif k == "move_trigger" and inst:
            for x in self._open(st, inst, sig.get("side") if sig.get("side_said") else None, ("pending",)):
                x["level"] = sig.get("trigger_to")
            w["said"] = "טריגר הוזז"
        elif k == "info" and sig.get("note") == "not_caught":
            side = sig.get("side") if sig.get("side_said") else None
            pend = [x for x in st["lots"].values() if x["status"] == "pending" and (not side or x["side"] == side)]
            insts = {x["inst"] for x in pend}
            if len(insts) == 1:
                for x in pend:
                    x.update(status="expired", closed_by=sig["id"])
                    w["cancel"].append(x["id"])
            w["said"] = "לא נתפס: הממתינה שלו בוטלה" if w["cancel"] else "לא נתפס"
        elif k == "unclear":
            w["tighten"] = False  # (1.528, the owner: a message not understood is only mailed)
            w["said"] = "לא הובן"
        return w

    def _exit(self, st, sig, now, w):
        lots = self._pick(st, sig, now)
        if lots is None:  # (1.532: which of his lots, not read exactly: nothing done, as the live path)
            w.update(unclear=True, said="לא ברור לאילו עסקאות שלו: לא נעשה כלום")
            return
        part = sig.get("part") if sig.get("kind") == "reduce" else None
        if sig.get("kind") == "reduce" and not part:
            part = 0.5 if sig.get("size") is None else max(0.0, 1 - float(sig["size"]))  # (a quick line's "down to")
        for x in lots:
            if part and part < 1 - 1e-9:
                x["left"] = round(x["left"] * (1 - part), 4)
            else:
                x.update(status="closed", closed_by=sig["id"], closed_at=now)
            w["closed_his"].append(x["id"])
        ours = self._ours([x["id"] for x in lots])
        w["close"] = {key: (part if part and part < 1 - 1e-9 else 1.0) for key in ours}
        sc = sig.get("scope") or {}
        if sc.get("which", "all") == "all" and not any(sc.get(f) for f in ("via_trigger", "yesterday", "before_week",
                                                                            "in_profit", "losers")):
            # (all of his in it: ours there with no lot of his left (orphans) go too)
            S = self.a.settings()
            side = sc.get("side") or (sig.get("side") if sig.get("side_said") else None)
            for o in self.a._get("ibkr", {"orders": {}})["orders"].values():
                if (o.get("strategy") == "mentor" and o.get("symbol") == sig.get("symbol") and o["status"] in ("sent", "open")
                        and o.get("mode", "paper") == S.get("ibkr_mode", "paper") and not o.get("exit_sent")
                        and (not side or (o.get("side") or "long") == side)):
                    w["close"].setdefault(o["key"], part if part and part < 1 - 1e-9 else 1.0)
        w["said"] = (f"{len(lots)} עסקאות שלו נסגרו" if not part or part >= 1 - 1e-9 else f"{part:.0%} מ-{len(lots)} עסקאות שלו")

    # ---------- the live path's side ----------
    def _did(self, sig):
        """What the live path did on his message: {"open": bool, "close": {our key: share}, "stop": bool, "tighten": bool,
        "status"}."""
        res = sig.get("result") or {}
        did = {"open": False, "close": {}, "stop": False, "tighten": bool(sig.get("tightened")), "status": sig["status"]}
        # (its reading: an entry it tried (the same executor's gates after it: his stop past the price, the other side
        #  held, the caps), not whether the market let it; a flip in an exit's words never opens live)
        did["open"] = (sig.get("kind") in ("enter", "flip") and sig["status"] not in ("unclear", "info", "ignored")
                       and not (sig.get("kind") == "flip" and sig.get("close_only")))
        for o in self.a._get("ibkr", {"orders": {}})["orders"].values():
            if o.get("strategy") == "mentor" and o.get("exit_by") == sig["id"]:
                base = o.get("of") or o["key"]
                did["close"][base] = did["close"].get(base, 0) + (o.get("filled") or 0)
        if sig.get("kind") == "stop" and sig["status"] == "done":
            did["stop"] = True
        return did

    def settle(self, now=None):
        """The rows whose live signal is settled: its DID filled in, and the two compared."""
        now = now or time.time()
        sigs = self.m._state()["signals"]
        with self.lock:
            st = self._state()
            changed = False
            for r in st["rows"]:
                if r["did"] is not None or r["seeded"]:
                    continue
                s = sigs.get(r["id"])
                if s is None:
                    r.update(did={"status": "gone"}, agree=None)
                    changed = True
                    continue
                if s["status"] not in FINAL and not (s["status"] == "armed" and r["kind"] in ("enter", "flip")):
                    continue
                if s["status"] == "unclear" and s.get("tighten") and not s.get("tightened") and now - s["ts"] < 120:
                    continue  # (its tightening on its way)
                did = self._did(s)
                r["did"] = did
                wo = r["would"]
                b_open, l_open = bool(wo.get("open")), did["open"]
                b_close, l_close = set(wo.get("close") or {}), set(did["close"])
                # (risk-adding: the book would open where the live path didn't, or keep a lot of ours it closed)
                r["risk"] = (b_open and not l_open) or bool(l_close - b_close)
                r["safer"] = (l_open and not b_open) or bool(b_close - l_close)
                r["agree"] = not r["risk"] and not r["safer"]
                changed = True
            if changed:
                self._save(st)

    # ---------- the minute's look ----------
    def tick(self, now=None):
        """His pending lots against his price (filled / off at his day's end), his stops reached (the lot closed in his
        book), his exits at his price; then settle."""
        now = now or time.time()
        with self.lock:
            st = self._state()
            changed = False
            for x in list(st["lots"].values()):
                if x["status"] == "open" and now - x["ts"] > self.LOT_DAYS * 86400:
                    x.update(status="dropped", closed_at=now)
                    changed = True
                    continue
                if x["status"] == "pending" and x.get("expires") and now >= x["expires"]:
                    x.update(status="expired", closed_at=now)
                    changed = True
                    continue
                if x["status"] not in ("open", "pending"):
                    continue
                p = self._his_now(x, now)
                if p is None:
                    continue
                kk = -1 if x["side"] == "short" else 1
                if x["status"] == "pending":
                    if x.get("candle") and self.m.candle_edge(x["candle"], now) is None:
                        continue
                    if (x["dir"] == "above" and p > x["level"]) or (x["dir"] == "below" and p < x["level"]):
                        x.update(status="open", filled_at=now, entry=x["level"])
                        changed = True
                    continue
                if x.get("entry") is None:
                    ref = (self.m._state()["signals"].get(x["id"]) or {}).get("ref") or {}
                    if ref.get("under"):
                        x["entry"] = under0(ref, x.get("under_symbol"))
                        changed = True
                stop = x.get("stop") or (x["entry"] - kk * x["stop_pts"] if x.get("stop_pts") and x.get("entry") else None)
                if stop and (stop - p) * kk > 0:
                    x.update(status="stopped", closed_at=now, closed_by="his_stop")
                    changed = True
                elif x.get("tp") and (p - x["tp"]) * kk >= 0 and (x["tp"] - (x.get("entry") or x["tp"])) * kk > 0:
                    x.update(status="target", closed_at=now, closed_by="his_tp")
                    changed = True
            for eid, e in list(st["exits"].items()):
                s, T = e["sig"], e["sig"].get("trigger") or {}
                # (the chaos review: his exit at his price ends with his trading day, as the live one; and never kept on)
                if not T or now >= self.m.day_end(s.get("ts") or e["ts"]) or now - e["ts"] > self.LOT_DAYS * 86400:
                    st["exits"].pop(eid)
                    changed = True
                    continue
                p = self._his_now(s, now)
                if p is None or not T:
                    continue
                if (T["dir"] == "above" and p > T["price"]) or (T["dir"] == "below" and p < T["price"]):
                    self._exit(st, s, now, {"open": [], "close": {}, "closed_his": [], "said": ""})
                    st["exits"].pop(eid)
                    changed = True
            if changed:
                self._save(st)
        self.settle(now)

    # ---------- seeding ----------
    def seed(self, now=None, skip=None):
        """Once: his messages kept so far replayed into the book (no live comparison for them): his lots as his messages
        leave them. A pending one whose day has ended is taken as not filled (its fill isn't known)."""
        from .mentor import parse
        now = now or time.time()
        with self.lock:
            st = self._state()
            if st.get("seeded"):
                return False
            st["seeded"] = now
            self._save(st)
        msgs = sorted(self.m._state()["msgs"], key=lambda m: m["ts"])
        sigs = self.m._state()["signals"]
        for m in msgs:
            if m["id"] == skip:
                continue
            with self.lock:
                st = self._state()
                ctx = self._one(st)
            p = parse(m["text"], ctx)
            s = sigs.get(m["id"]) or {}
            if s.get("status") == "ignored":
                continue
            sig = {**p, "id": m["id"], "ts": m["ts"], "text": m["text"], "ref": s.get("ref")}
            self.observe(sig, m["ts"], seeding=True)
            with self.lock:  # (his pending ones of a day already over: not filled, as far as is known)
                st = self._state()
                for x in st["lots"].values():
                    if x["status"] == "pending" and x.get("expires") and x["expires"] <= now:
                        x.update(status="expired", closed_at=x["expires"], unknown=True)
                self._save(st)
        return True

    def _one(self, st):
        names = {x["inst"] for x in st["lots"].values() if x["status"] in ("open", "pending")}
        return next(iter(names)) if len(names) == 1 else None

    # ---------- the page ----------
    def orphans(self):
        """Our records of his with no open lot of his in the book (today: the BITX short from his 49,850 limit that never
        filled in his book)."""
        S = self.a.settings()
        st = self._state()
        out = []
        for o in self.a._get("ibkr", {"orders": {}})["orders"].values():
            if (o.get("strategy") != "mentor" or o["status"] not in ("sent", "open") or o.get("exit_sent")
                    or o.get("mode", "paper") != S.get("ibkr_mode", "paper")):
                continue
            lot = st["lots"].get(o.get("signal"))
            if lot is None or lot["status"] != "open":
                out.append({"key": o["key"], "symbol": o["symbol"], "side": o.get("side") or "long", "qty": o.get("filled") or o.get("qty"),
                            "signal": o.get("signal"), "his": lot and lot["status"],
                            "why": "אין לו עסקה כזו (לפי ההודעות שלו)" if lot is None else
                            f"אצלו: {dict(expired='לא התמלאה', cancelled='בוטלה', closed='נסגרה', stopped='נסגרה בסטופ', pending='עוד ממתינה', target='הגיעה ליעד', dropped='ישנה מדי').get(lot['status'], lot['status'])}"})
        return out

    def view(self):
        st = self._state()
        live = [r for r in st["rows"] if not r["seeded"] and r["trading"]]
        settled = [r for r in live if r.get("did") is not None and r.get("agree") is not None]
        risk = [r for r in settled if r.get("risk")]
        safer = [r for r in settled if r.get("safer")]
        lots = sorted([x for x in st["lots"].values() if x["status"] in ("open", "pending")], key=lambda x: x["ts"])
        return {"since": st.get("seeded"), "messages": len(live), "settled": len(settled),
                "agree": sum(1 for r in settled if r["agree"]), "risk": len(risk), "safer": len(safer),
                "go": len(live) >= self.GO_MSGS and not risk, "go_msgs": self.GO_MSGS,
                "rows": [{k: r.get(k) for k in ("id", "ts", "text", "kind", "symbol", "would", "did", "agree", "risk", "safer")}
                         for r in reversed(live[-40:])],
                "lots": [{k: x.get(k) for k in ("id", "inst", "symbol", "side", "ts", "status", "left", "entry", "stop", "level",
                                                "dir", "expires", "via_trigger")} for x in lots],
                "orphans": self.orphans()}

