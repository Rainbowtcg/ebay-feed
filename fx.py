#!/usr/bin/env python3
"""Daily exchange rates to A$: writes rates.json (read by feedlib.py) and rates.js (read by index.html).

Source: open.er-api.com (free, updated once a day). Run at the start of every eBay feed and shop scan.
Safety: a rate that is missing, or more than 25% away from the last good one, is not used; the last good one stays.
If the lookup fails, the files are left as they are.
"""
import json, os, sys, urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from feedlib import FX  # noqa: E402  (last good rates: rates.json when there is one, else the built-in ones)

URL = "https://open.er-api.com/v6/latest/AUD"


def merge(old, per_aud):
    """New A$-per-unit rates from units-per-A$ figures, keeping the old rate where the new one looks wrong."""
    out, kept = {}, []
    for cur, was in old.items():
        if cur == "AUD":
            out[cur] = 1
            continue
        try:
            new = 1 / float(per_aud[cur])
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            new = 0
        if 0.75 <= new / was <= 1.25:
            out[cur] = float(f"{new:.5g}")
        else:
            out[cur] = was
            kept.append(cur)
    return out, kept


def main():
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, headers={"User-Agent": "ebay-feed"}), timeout=30) as r:
            d = json.load(r)
        if d.get("result") != "success" or d.get("base_code") != "AUD":
            raise ValueError("unexpected reply")
        per_aud = d["rates"]
    except Exception as e:
        print(f"::warning::Exchange rates not updated ({e}); keeping the last ones")
        return
    rates, kept = merge(FX, per_aud)
    if kept:
        print("::warning::Kept the old rate for " + ", ".join(kept))
    out = {"generated": datetime.now(timezone.utc).isoformat(timespec="minutes"), "source": "open.er-api.com",
           "rates_of": d.get("time_last_update_utc", ""), "aud_per_unit": rates}
    with open(os.path.join(HERE, "rates.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    with open(os.path.join(HERE, "rates.js"), "w", encoding="utf-8") as f:
        f.write("window.FX_LIVE=" + json.dumps(rates) + ";\n")
    print("Rates:", rates)


if __name__ == "__main__":
    main()
