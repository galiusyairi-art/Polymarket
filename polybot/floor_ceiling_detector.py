"""Floors and ceilings, strictly causal (the owner & advisor, 11.12.2026: the Big 4 tab becomes a live radar that marks
floors and ceilings minute by minute; the owner trades by hand, nothing here places an order).

One function, detect(), is used both for the history drawn when a chart opens and for the live scan, so what the chart
shows for a past bar is exactly what the live scan said at that bar's close.

A signal at bar t reads only bars <= t. Everything it uses is computed from bars before t, or from bar t itself:
  ATR(14) and the 20-bar average volume are taken over the bars BEFORE t, so the tolerance does not move with the bar
  being judged; the session VWAP (Strict only) runs from the session's first bar through t.
The cooldown depends on the signals already made, which depend only on earlier bars. So detect(bars[:k]) gives the same
signals at bars < k as detect(bars) does: nothing repaints (tests/test_polybot.py checks it bar by bar).

Floor at bar t (the ceiling is the exact mirror: it is computed as the floor of the prices negated):
1. A move down into it: Close[t-1] < Open[t-M], and at least 2 of the M bars before t closed below their open.
2. A local extreme: min(Low[t-1], Low[t]) is the lowest low of the last L bars, t included.
3. Two candles at one level, tol = max(0.02, tol_mult * ATR(14)):
   Tweezer: |Low[t] - Low[t-1]| <= tol.
   Spring (a toggle, on by default): Low[t] pokes below Low[t-1] by at most 1.5 * tol and Close[t] is back above Low[t-1].
4. Rejection: Close[t] above the middle of bar t's range.
5. Volume (Balanced, Strict): max(Vol[t-1], Vol[t]) >= vol_mult * the 20-bar average volume.
6. Stretch (Strict, intraday only): the level at least 1.0 ATR below the session VWAP. A daily chart has no session
   VWAP, so on 1d Strict goes without this one condition (said on the page).
7. Cooldown: no second floor within COOLDOWN bars of the last one, unless it is lower (a deeper new extreme).
On intraday charts the two candles must be of one session (a pair across the night is not a level).
"""

ATR_N = 14
VOL_N = 20
COOLDOWN = 3
MIN_TOL = 0.02
SPRING_X = 1.5

PRESETS = {
    "sensitive": {"M": 3, "L": 6, "tol_mult": 0.25, "vol_mult": None, "stretch": None},
    "balanced": {"M": 4, "L": 10, "tol_mult": 0.18, "vol_mult": 1.1, "stretch": None},
    "strict": {"M": 5, "L": 15, "tol_mult": 0.12, "vol_mult": 1.4, "stretch": 1.0},
}
DEFAULT_PRESET = "balanced"


def _atr_before(o, h, l, c):
    """atr[t]: Wilder's ATR(14) of the bars before t (None until 14 true ranges exist)."""
    n = len(c)
    out = [None] * n
    tr = []
    a = None
    for t in range(1, n):
        # (the true range of bar t-1, which needs the close of t-2)
        i = t - 1
        r = h[i] - l[i] if i == 0 else max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
        tr.append(r)
        if len(tr) == ATR_N:
            a = sum(tr) / ATR_N
        elif len(tr) > ATR_N:
            a = (a * (ATR_N - 1) + r) / ATR_N
        out[t] = a
    return out


def _vol_avg_before(v):
    """avg[t]: the mean volume of the VOL_N bars before t (None until there are VOL_N)."""
    n = len(v)
    out = [None] * n
    s = 0.0
    for t in range(n):
        if t >= VOL_N:
            out[t] = s / VOL_N
        s += v[t]
        if t >= VOL_N:
            s -= v[t - VOL_N]
    return out


def _vwap(h, l, c, v, session):
    """The session's VWAP through each bar (typical price; the session's first bar starts it again)."""
    out = [None] * len(c)
    pv = vv = 0.0
    for t in range(len(c)):
        if t == 0 or session[t] != session[t - 1]:
            pv = vv = 0.0
        tp = (h[t] + l[t] + c[t]) / 3.0
        pv += tp * v[t]
        vv += v[t]
        out[t] = pv / vv if vv > 0 else tp
    return out


def _floors(o, h, l, c, v, session, P, spring, intraday):
    """The floors of these bars: [(t, kind, level, delta, vol_ratio, tol)]."""
    M, L, tol_mult, vol_mult, stretch = P["M"], P["L"], P["tol_mult"], P["vol_mult"], P["stretch"]
    n = len(c)
    atr = _atr_before(o, h, l, c)
    vavg = _vol_avg_before(v)
    vwap = _vwap(h, l, c, v, session) if (stretch and intraday) else None
    out = []
    last_t, last_lvl = None, None
    for t in range(max(M, L - 1, 1), n):
        a = atr[t]
        if a is None:
            continue
        if intraday and session[t] != session[t - 1]:
            continue
        # 1. the move down into it
        if not c[t - 1] < o[t - M]:
            continue
        if sum(1 for i in range(t - M, t) if c[i] < o[i]) < 2:
            continue
        # 2. the local extreme
        lvl = min(l[t - 1], l[t])
        if lvl > min(l[t - L + 1:t + 1]):
            continue
        # 3. the two candles at one level
        tol = max(MIN_TOL, tol_mult * a)
        delta = abs(l[t] - l[t - 1])
        if delta <= tol:
            kind = "tweezer"
        elif spring and l[t] < l[t - 1] and l[t - 1] - l[t] <= SPRING_X * tol and c[t] > l[t - 1]:
            kind = "spring"
        else:
            continue
        # 4. the rejection
        if not c[t] > (l[t] + h[t]) / 2.0:
            continue
        # 5. the volume
        ratio = (max(v[t - 1], v[t]) / vavg[t]) if vavg[t] else None
        if vol_mult is not None and (ratio is None or ratio < vol_mult):
            continue
        # 6. the stretch from the session's VWAP
        if vwap is not None and not vwap[t] - lvl >= stretch * a:
            continue
        # 7. the cooldown
        if last_t is not None and t - last_t < COOLDOWN and not lvl < last_lvl:
            continue
        last_t, last_lvl = t, lvl
        out.append((t, kind, lvl, delta, ratio, tol))
    return out


def detect(bars, preset=DEFAULT_PRESET, spring=True, intraday=True, session=None):
    """The floors and ceilings of these bars, oldest first.

    bars: [(ts, open, high, low, close, volume)], oldest first, closed bars only (a forming bar is judged with preview()).
    session: each bar's session (a day's key); by default the New York date of ts, for intraday bars.
    Returns [{"i", "ts", "side": "floor" | "ceiling", "kind": "tweezer" | "spring", "level", "delta", "vol_ratio", "tol"}].
    """
    P = PRESETS[preset] if isinstance(preset, str) else preset
    if not bars:
        return []
    ts = [b[0] for b in bars]
    o = [float(b[1]) for b in bars]
    h = [float(b[2]) for b in bars]
    l = [float(b[3]) for b in bars]
    c = [float(b[4]) for b in bars]
    v = [float(b[5] or 0) for b in bars]
    if session is None:
        session = [session_of(x) for x in ts] if intraday else [0] * len(ts)
    out = []
    for t, kind, lvl, delta, ratio, tol in _floors(o, h, l, c, v, session, P, spring, intraday):
        out.append({"i": t, "ts": ts[t], "side": "floor", "kind": kind, "level": round(lvl, 4), "delta": round(delta, 4),
                    "vol_ratio": None if ratio is None else round(ratio, 2), "tol": round(tol, 4)})
    # (the ceiling: the floor of the bars turned upside down, highs and lows changing places)
    neg = _floors([-x for x in o], [-x for x in l], [-x for x in h], [-x for x in c], v, session, P, spring, intraday)
    for t, kind, lvl, delta, ratio, tol in neg:
        out.append({"i": t, "ts": ts[t], "side": "ceiling", "kind": kind, "level": round(-lvl, 4), "delta": round(delta, 4),
                    "vol_ratio": None if ratio is None else round(ratio, 2), "tol": round(tol, 4)})
    out.sort(key=lambda s: (s["i"], s["side"]))
    return out


def preview(bars, forming, preset=DEFAULT_PRESET, spring=True, intraday=True):
    """The marks the bar still forming would make if it closed now (shown faint until it closes): detect() over the
    closed bars and the forming one, its signals at the forming bar only."""
    if not forming:
        return []
    allb = list(bars) + [tuple(forming)]
    n = len(allb) - 1
    return [s for s in detect(allb, preset, spring, intraday) if s["i"] == n]


def session_of(ts):
    """The New York date of a time (seconds), as an int YYYYMMDD: a session's key."""
    import datetime as dt
    from zoneinfo import ZoneInfo
    d = dt.datetime.fromtimestamp(ts, ZoneInfo("America/New_York")).date()
    return d.year * 10000 + d.month * 100 + d.day
