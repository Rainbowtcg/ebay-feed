#!/usr/bin/env python3
"""Card Stars (cardstars.com.au) price check. PART OF THE FINDER: do not delete.

Reads Card Stars' own public price feed: free, no key, rebuilt hourly, made for programs
(documented at https://www.cardstars.com.au/for-aggregators). Their terms: credit Card Stars, link each row's url.
The feed has raw cards from Australian shops. It has no slabs, postage or shop names.

Runs from .github/workflows/cardstars.yml: once a day, by hand, and whenever this file changes.
Reads   tcg.json (TCGplayer market, matched on the TCGplayer product id)
Writes  cardstars.json: Near Mint cards from A$8, each beside its market price in A$ where we have one
"""
import json, os, sys, time, urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
FEED = "https://www.cardstars.com.au/feeds/"
UA = "RainbowTCG-ebay-feed/1.0 (Australian card price check; github.com/Rainbowtcg/ebay-feed)"
MIN = 8


def get(path):
    q = urllib.request.Request(FEED + path, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(q, timeout=60) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def rows_of(d):
    return d if isinstance(d, list) else next((v for v in d.values() if isinstance(v, list)), [])


def fin(s):
    s = str(s or "").lower().replace(" ", "")
    return ("1" if "1st" in s or "first" in s else "") + ("r" if "reverse" in s else "h" if "holo" in s else "n")


def main():
    rows, page = [], 1
    try:
        while page <= 12:
            r = rows_of(get(f"prices.json?game=pokemon&page={page}"))
            rows += r
            if len(r) < 5000:
                break
            page += 1
            time.sleep(3)
    except Exception as e:                      # refused or down: keep the last results and say why
        body = getattr(e, "read", lambda: b"")()[:200]
        print(f"Card Stars: stopped on page {page}: {e!r} {body!r}")
        sys.exit(1)
    if not rows:
        print("Card Stars: the feed was empty, keeping the last results")
        sys.exit(1)
    market = {}
    for num, name, st, f, usd, aud, lang, pid in json.load(open(os.path.join(HERE, "tcg.json"), encoding="utf-8"))["cards"]:
        market.setdefault(str(pid), {})[fin(f)] = aud
    out = []
    for x in rows:
        p = x.get("lowest_price_aud")
        if x.get("condition") != "NM" or not x.get("in_stock") or not p or float(p) < MIN:
            continue
        m = market.get(str(x.get("tcgplayer_product_id")), {})
        out.append([x.get("name"), x.get("set_name"), x.get("collector_number"), x.get("finish"), x.get("language"),
                    float(p), m.get(fin(x.get("finish"))), x.get("quantity_available"), x.get("url"), x.get("tcgplayer_product_id")])
    out.sort(key=lambda r: (r[5] / r[6]) if r[6] else 9)
    json.dump({"at": datetime.now(timezone.utc).isoformat(timespec="minutes"), "source": "Card Stars, https://www.cardstars.com.au",
               "listings": len(rows), "cols": ["name", "set", "num", "finish", "lang", "price", "market", "qty", "url", "tcg"], "cards": out},
              open(os.path.join(HERE, "cardstars.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(f"Card Stars: {len(rows)} listings, {len(out)} Near Mint from A${MIN}, {sum(1 for r in out if r[6])} with a market price")


if __name__ == "__main__":
    main()
