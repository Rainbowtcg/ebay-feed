"""How many of eBay's 5,000 daily calls are left, so the extra sweeps never use up what the morning feed needs."""
import json, os, sys, urllib.request
from datetime import datetime, timedelta, timezone

FEED_NEEDS = 3200          # one morning feed: about 2,900 calls, plus room to spare
FLOOR = 250                # always left over for the shop scans' live checks
WATCH_HOUR = 50            # calls an hour kept for the just-listed watcher until eBay's count restarts, so nothing else can blind it


def left(tok):
    """(calls left, when the count restarts) from eBay itself, or (None, None) if it won't say."""
    try:
        r = urllib.request.Request("https://api.ebay.com/developer/analytics/v1_beta/rate_limit/?api_name=browse&api_context=buy", headers={"Authorization": "Bearer " + tok})
        with urllib.request.urlopen(r, timeout=30) as h:
            d = json.load(h)
        for a in d.get("rateLimits") or []:
            for s in a.get("resources") or []:
                if s.get("name") == "buy.browse":
                    x = max(s["rates"], key=lambda k: k.get("timeWindow", 0) if k.get("timeWindow", 0) <= 86400 else 0)
                    n, reset = int(x["remaining"]), datetime.fromisoformat(x["reset"].replace("Z", "+00:00"))
                    if reset <= datetime.now(timezone.utc):      # eBay goes on showing yesterday's count for a while after it restarts
                        n, reset = int(x.get("limit") or 5000) - 100, reset + timedelta(days=1)
                    return n, reset
    except Exception as e:
        print("quota: eBay didn't say how many calls are left:", str(e)[:120], file=sys.stderr)
    return None, None


def spare(tok, name, need):
    """How many calls a sweep may use now: what's left after keeping the morning feed's share, until that feed has run."""
    n, reset = left(tok)
    if n is None:
        return need
    try:
        d = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "listings.json"), encoding="utf-8"))
        ran = d.get("calls") and datetime.fromisoformat(d["generated"].replace("Z", "+00:00")) >= reset - timedelta(hours=24)
    except Exception:
        ran = False
    keep = FLOOR if ran else FEED_NEEDS
    if name == "just listed":
        keep = 10 if ran else FEED_NEEDS           # the watcher may use its own share
    else:
        keep += round(WATCH_HOUR * max(0, (reset - datetime.now(timezone.utc)).total_seconds() / 3600))
    s = max(0, n - keep)
    print(f"quota: {n} eBay calls left until {reset:%d %b %H:%M} UTC (now {datetime.now(timezone.utc):%d %b %H:%M}); {name} may use {s}, wants {need}")
    return s
