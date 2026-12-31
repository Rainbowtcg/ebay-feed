#!/usr/bin/env python3
"""Card Stars (cardstars.com.au) price check. PART OF THE FINDER: do not delete.

Reads Card Stars' own public price feed: free, no key, rebuilt hourly, made for programs
(documented at https://www.cardstars.com.au/for-aggregators). Their terms: credit Card Stars, link each row's url.
The feed has raw cards from Australian shops. It has no slabs, postage or shop names.

Runs hourly inside fresh.yml (--hourly skips itself until an hour has passed), and from cardstars.yml by hand or
whenever this file changes.
Reads   tcg.json (TCGplayer market, matched on the TCGplayer product id), gemrates.json (sold values by PSA grade)
Writes  cardstars.json: Near Mint cards from A$8, each beside its market price in A$ where we have one
        cardstars_seen.json: what has been alerted, so each card is sent once (again only if 10% cheaper)

Phone alert (a GitHub issue, ALERT_ISSUE=1) for a Near Mint card that either
  - still makes A$MIN_NET or more if it only grades PSA 7, after grading, selling costs and A$POST postage; or
  - is 25% or more, and A$20 or more, under its TCGplayer market price
Read only: it never buys or contacts anyone.
"""
import json, os, re, subprocess, sys, time, urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
FEED = "https://www.cardstars.com.au/feeds/"
UA = "RainbowTCG-ebay-feed/1.0 (Australian card price check; github.com/Rainbowtcg/ebay-feed)"
MIN = 8
POST, MIN_NET, UNDER, MIN_GAP, REDROP, MAX_AGE = 10, 20, 0.75, 20, 0.90, 75
STAMP = "/tmp/cardstars_last"        # when this machine last read the feed


def load(f, default):
    try:
        return json.load(open(os.path.join(HERE, f), encoding="utf-8"))
    except Exception:
        return default


def slug(s):
    s = str(s or "").lower().replace("é", "e").replace("&amp;", "&").replace("'", "").replace("’", "")
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def grade_values():
    """{(set, card page name): row} from the weekly PriceCharting reads. Rows older than MAX_AGE days are left out."""
    old = (datetime.now(timezone.utc) - timedelta(days=MAX_AGE)).strftime("%Y-%m-%d")
    g = load("gemrates.json", {})
    out = {}
    for part in ("targets", "cards"):
        for k, v in g.get(part, {}).items():
            a = k.split("/")
            if len(a) >= 2 and (v.get("day") or v.get("checked") or "") >= old:
                out[(slug(a[-2]).removeprefix("pokemon-"), slug(a[-1]))] = v
    return out, g.get("rules", {})


def net(value, cost, rules):
    fee = next((f for top, f in rules.get("fee_tiers", []) if value <= top), 820)
    return round(value * rules.get("sell_keep", 0.783) - fee - cost)


def judge(x, market, G, rules):
    """(score, reason) if this Near Mint row deserves an alert, else None."""
    price, f = float(x["lowest_price_aud"]), fin(x.get("finish"))
    v = None
    if x.get("language") == "English" and x.get("collector_number"):
        num = re.sub(r"^0+(?=.)", "", str(x["collector_number"]).split("/")[0])
        tail = ("-reverse-holo" if "r" in f else "") + ("-1st-edition" if "1" in f else "")
        v = G.get((slug(x.get("set_name")), slug(f"{x.get('name')}{tail}-{num}")))   # the whole name must match: no error or stamped cards
    g = (v or {}).get("v") or {}
    p7, p8, thin = g.get("PSA 7"), g.get("PSA 8"), (v or {}).get("thin") or []
    if p7 and "PSA 7" not in thin and (not p8 or p7 <= p8 * 1.1):
        n7 = net(p7, price + POST, rules)
        if n7 >= MIN_NET:
            why = f"about A${n7:,} profit even at PSA 7 (sells about A${p7:,})"
            if p8:
                why += f", A${net(p8, price + POST, rules):,} at PSA 8" + (" (few sales)" if "PSA 8" in thin else "")
            return n7, why
    if market and price <= market * UNDER and market - price >= MIN_GAP and (not g.get("Raw") or price <= g["Raw"] * 0.9):
        return round(market - price), f"{round(100 - 100 * price / market)}% under its A${market:,} market price"
    return None


def alert(finds):
    seen, now = load("cardstars_seen.json", {}), datetime.now(timezone.utc)
    old = (now - timedelta(days=60)).strftime("%Y-%m-%d")
    seen = {k: s for k, s in seen.items() if s["d"] >= old}
    new = [q for q in sorted(finds, key=lambda q: -q[0]) if q[3] not in seen or q[2] <= REDROP * seen[q[3]]["p"]][:8]
    print(f"Card Stars alerts: {len(finds)} fit, {len(new)} new")
    for q in new:
        print("  ", *q)
    if not new or os.environ.get("ALERT_ISSUE") != "1":
        return
    body = (f"@{os.environ.get('ALERT_MENTION', 'Rainbowtcg')} Listed as Near Mint by an Australian shop on Card Stars. "
            "Ask for front and back photos and check recent sales before buying.\n\n" + "\n".join(
                f"- **A${p:,.2f} + post** {t}  \n  {why}  \n  {u}" for _, why, p, u, t in new))
    title = f"Card Stars: {new[0][4][:60]}" + (f" +{len(new) - 1} more" if len(new) > 1 else "")
    r = subprocess.run(["gh", "issue", "create", "--title", title, "--body", body], cwd=HERE, capture_output=True, text=True, timeout=120)
    print(r.stdout.strip() or r.stderr.strip())
    if r.returncode == 0:                       # remember them only once the alert has gone out
        seen.update({q[3]: {"d": now.strftime("%Y-%m-%d"), "p": q[2]} for q in new})
        json.dump(seen, open(os.path.join(HERE, "cardstars_seen.json"), "w", encoding="utf-8"), indent=1)
        open(os.path.join(HERE, ".found"), "w").close()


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
    if "--hourly" in sys.argv and os.path.exists(STAMP) and time.time() - os.path.getmtime(STAMP) < 3300:
        return
    open(STAMP, "w").close()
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
    G, rules = grade_values()
    out, finds = [], []
    for x in rows:
        p = x.get("lowest_price_aud")
        if x.get("condition") != "NM" or not x.get("in_stock") or not p:
            continue
        m = market.get(str(x.get("tcgplayer_product_id")), {})
        hit = judge(x, m.get(fin(x.get("finish"))), G, rules)
        if hit:
            finds.append((*hit, float(p), x.get("url"), f"{x.get('name')} {x.get('collector_number') or ''}, {x.get('set_name')}, {x.get('finish')} ({x.get('language')})"))
        if float(p) < MIN:
            continue
        out.append([x.get("name"), x.get("set_name"), x.get("collector_number"), x.get("finish"), x.get("language"),
                    float(p), m.get(fin(x.get("finish"))), x.get("quantity_available"), x.get("url"), x.get("tcgplayer_product_id")])
    out.sort(key=lambda r: (r[5] / r[6]) if r[6] else 9)
    last = load("cardstars.json", {})
    if last.get("cards") != out or last.get("listings") != len(rows):      # nothing changed: no need to save again
        json.dump({"at": datetime.now(timezone.utc).isoformat(timespec="minutes"), "source": "Card Stars, https://www.cardstars.com.au",
                   "listings": len(rows), "cols": ["name", "set", "num", "finish", "lang", "price", "market", "qty", "url", "tcg"], "cards": out},
                  open(os.path.join(HERE, "cardstars.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(f"Card Stars: {len(rows)} listings, {len(out)} Near Mint from A${MIN}, {sum(1 for r in out if r[6])} with a market price")
    alert(finds)


if __name__ == "__main__":
    main()
