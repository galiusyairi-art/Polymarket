"""The owner's 25% goal (28.12.2026): read-only download of 1-minute bars for the confirmation names, fixed before any
of their data was seen (PREREG_HTF, the team): IONQ and TSLL (the owner's watchlist, reported only), the control six
(AAPL, MSFT, AMZN, META, MU, SOXL; never fitted) and nine liquid names the owner did not pick, for a powered 15m test
(GOOGL, AVGO, NFLX, JPM, LLY, ORCL, QCOM, UBER, XOM). Alpaca Market Data v2, feed sip (iex if refused), adjustment
raw (no split adjustment: the radar sees raw prices), regular hours, 12.2024-12.2026, one gzip CSV a month (t, o, h,
l, c, v; t = the bar's start, unix seconds). (30.12.2026: also the original nine, raw, and the history from 01.2021.) It never trades, never deploys; the keys (Actions secrets) are never logged.
"""
import datetime as dt
import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
BARS = "https://data.alpaca.markets/v2/stocks/{sym}/bars"
NAMES = {"orig": ["AMD", "COIN", "INTC", "NVDA", "PLTR", "QQQ", "SNDK", "TQQQ", "TSLA"],
         "watch": ["IONQ", "TSLL"], "control": ["AAPL", "MSFT", "AMZN", "META", "MU", "SOXL"],
         "extra": ["GOOGL", "AVGO", "NFLX", "JPM", "LLY", "ORCL", "QCOM", "UBER", "XOM"]}
FIRST, LAST = (2021, 1), (2026, 12)  # (30.12.2026, the owner's OK: the history from 2021, for the test's power)


def log(*a):
    print(*a, flush=True)


def get(url, creds, tries=8):
    hdrs = {"APCA-API-KEY-ID": creds[0], "APCA-API-SECRET-KEY": creds[1], "Accept": "application/json",
            "User-Agent": "atlas-research"}
    last = None
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=hdrs), timeout=60) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                last = e
                time.sleep(min(60, 2 * 2 ** k))
                continue
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
            time.sleep(min(60, 2 * 2 ** k))
    raise last


def months():
    y, m = FIRST
    while (y, m) <= LAST:
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def fetch(sym, y, m, feed, creds):
    start = dt.datetime(y, m, 1, tzinfo=NY)
    end = dt.datetime(y + (m == 12), 1 if m == 12 else m + 1, 1, tzinfo=NY)
    rows, token = [], None
    while True:
        p = {"timeframe": "1Min", "start": start.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
             "end": end.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 10000,
             "adjustment": "raw", "feed": feed}
        if token:
            p["page_token"] = token
        d = get(BARS.format(sym=sym) + "?" + urllib.parse.urlencode(p), creds)
        rows += d.get("bars") or []
        token = d.get("next_page_token")
        time.sleep(0.35)
        if not token:
            break
    out = []
    for b in rows:
        t = int(dt.datetime.fromisoformat(b["t"].replace("Z", "+00:00")).timestamp())
        ny = dt.datetime.fromtimestamp(t, NY)
        if 570 <= ny.hour * 60 + ny.minute < 960:
            out.append((t, b["o"], b["h"], b["l"], b["c"], int(round(b["v"]))))
    return sorted(set(out))


def main():
    if "--selftest" in sys.argv:
        assert len(list(months())) == 72 and sum(len(v) for v in NAMES.values()) == 26
        log("selftest ok")
        return
    creds = (os.environ.get("ALPACA_API_KEY_ID", "").strip(), os.environ.get("ALPACA_API_SECRET_KEY", "").strip())
    if not all(creds):
        sys.exit("no Alpaca keys in the environment")
    out = sys.argv[sys.argv.index("--out") + 1]
    os.makedirs(out, exist_ok=True)
    today = dt.datetime.now(NY).date()
    manifest = []
    for group, syms in NAMES.items():
        for sym in syms:
            for y, m in months():
                closed = dt.date(y + (m == 12), 1 if m == 12 else m + 1, 1) <= today
                if any(os.path.exists(os.path.join(out, f"{sym}_{y:04d}-{m:02d}_{f}.csv.gz")) for f in ("sip", "iex")) and closed:
                    continue
                feed = "sip"
                try:
                    rows = fetch(sym, y, m, "sip", creds)
                except urllib.error.HTTPError as e:
                    if e.code != 403:
                        raise
                    feed, rows = "iex", fetch(sym, y, m, "iex", creds)
                name = f"{sym}_{y:04d}-{m:02d}_{feed}" + ("" if closed else ".partial") + ".csv.gz"
                with gzip.open(os.path.join(out, name), "wt", compresslevel=9) as f:
                    f.write("t,o,h,l,c,v\n")
                    for r in rows:
                        f.write(",".join(str(x) for x in r) + "\n")
                manifest.append({"group": group, "sym": sym, "ym": f"{y:04d}-{m:02d}", "feed": feed, "bars": len(rows)})
                log(f"{group} {sym} {y:04d}-{m:02d}: {len(rows)} bars ({feed})")
    with open(os.path.join(out, "manifest.json"), "w") as f:
        json.dump({"names": NAMES, "adjustment": "raw", "months": manifest}, f, indent=1)


if __name__ == "__main__":
    main()
