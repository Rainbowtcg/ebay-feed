#!/usr/bin/env python3
"""Hollowlog Cards (NZ) check: flags their in-stock cards priced under value. Runs after each shop scan.

Reads   stores.json, values.json (PriceCharting sales), tcg.json (TCGplayer market), rates.json, hollowlog.json (last run)
Writes  hollowlog.json (for hollowlog.html), and a short section at the end of digest.md

How a card is valued (cautious on purpose):
  - raw: the LOWER of PriceCharting's raw price and TCGplayer market. PriceCharting's is ignored when it's older than
    MAX_AGE days, thin, or above the card's own PSA 8 (a sign of a misfiled sale).
  - those are Near Mint prices, and the shop says its cards are "played unless stated otherwise", so they're cut:
    no condition in the title = LP 75%, MP 55%, HP 35%, damaged 20%.
  - a card only TCGplayer prices is looked up on PriceCharting (up to LOOKUPS a run, kept PC_DAYS) before it's believed:
    TCGplayer runs high on thin cards (Machamp 16/165 reverse: market A$185, sells about A$65). If the lookup fails the
    card is still listed, marked "unconfirmed", and never called worth buying on its own.
  - slabs: PriceCharting sales at that grade, never a thin or old one.
Flagged = shop price at or under UNDER of that value and at least MIN_SAVE cheaper. Postage is only shown at the shop's
checkout, so stores.json's assumed post is used to say whether a card pays on its own or only in a bundle.
"""
import json, os, re, sys
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from enrich import Values, TcgPrices  # noqa: E402
from feedlib import grade_of  # noqa: E402
from megacash_prices import card_of  # noqa: E402
import pc_more, time, urllib.parse  # noqa: E402
from pc_prices import Blocked  # noqa: E402

SHOP = "hollowlogcards.co.nz"
UNDER, MIN_SAVE, MAX_AGE, NEW_DAYS = 0.80, 5, 45, 3
LOOKUPS, PC_DAYS = 25, 10
SPECIAL_SET = re.compile(r"calendar|exclusive|jumbo|league|staff|prerelease|promo|sticker|world championship|blister|trick or trade|battle academy|celebrations|classic collection", re.I)
PLAYED = [(r"\bDMG\b|damaged|creased", "damaged", 0.20), (r"\bHP\b|heav(?:y|ily) play", "HP", 0.35),
          (r"\bMP\b|moderate", "MP", 0.55), (r"\bLP\b|light(?:ly)? play", "LP", 0.75), (r"\bNM\b|near mint", "NM", 1.0)]
HEAD = "## Hollowlog Cards (NZ): under value"


def load(n, d):
    try:
        return json.load(open(os.path.join(HERE, n), encoding="utf-8"))
    except (OSError, ValueError):
        return d


def tidy(t):
    """Shop title -> the wording the matcher expects: "Graded Machamp Holo (8/102) ... Game - PSA Vg 3" etc."""
    t = re.sub(r"^\s*Graded\s+", "", t)
    t = re.sub(r"[(\[]\s*([A-Za-z]{0,4}\d+\s*/\s*[A-Za-z-]*\d*[A-Za-z-]*|[A-Za-z]{2,5}\d+)\s*[)\]]", r" \1 ", t)
    t = re.sub(r"\bGame\b", "Base Set", t)
    t = re.sub(r"\b(PSA|CGC|BGS|TAG|SGC)\s+(?:Poor|Fair|Good|Vg/?-?Ex\+?|Vg\+?|Ex/?-?Mt\+?|Ex(?:cellent)?\+?|Nm/?-?(?:Mt|Mint)\+?|Near Mint\+?|Mint\+?)\s+(?=\d)",
               r"\1 ", t, flags=re.I)
    return re.sub(r"\s+", " ", t).strip()


def condition(t):
    for rx, name, f in PLAYED:
        if re.search(rx, t, 0 if rx.startswith(r"\b") and "|" not in rx else re.I):
            return name, f
    return "not stated", 0.75


def value(title, V, T, today):
    """(A$ value for this copy, grade, notes, link) or None."""
    t = tidy(title)
    slab = title.startswith("Graded") or grade_of(t) not in ("", "Raw", "raw?")
    if re.search(r"topps|sticker|bandai|carddass|topsun|flipz|korean|\bkor\b|chinese|s\.cn|yu-?gi|digimon|playing card|error|swirl|crosshatch|stamp|prerelease", t, re.I):
        return None                       # other products and odd printings: the ordinary card's price says nothing
    hit = V.find(t, nm=not slab)
    if hit:
        c, g, v = hit
        base = g if g in c["g"] else (re.search(r"of ((?:PSA|CGC|BGS) [\d.]+)", g) or [None, g])[1]
        old = (today - datetime.fromisoformat((c.get("checked") or "2000-01-01")[:10]).replace(tzinfo=timezone.utc)).days > MAX_AGE
        if old or base in (c.get("thin") or []) or (g == "Raw" and v > (c["g"].get("PSA 8") or 1e9)):
            hit = None
    if slab:
        if not hit:
            return None
        c, g, v = hit
        return v, g, f"PriceCharting {c.get('checked')}", "https://www.pricecharting.com" + (c.get("pc") or ""), False, 1.0
    m = T.find(t)
    if m:                                 # "Stunky 102/130" also exists as a calendar promo: not this card unless the title says so
        st = re.search(r"\(([^()]*(?:\([^()]*\))?[^()]*)\)$", m[1])
        sp = SPECIAL_SET.search(st.group(1)) if st else None
        if sp and sp.group(0).lower() not in t.lower():
            m = None
    if not hit and not m:
        return None
    cands = []
    if hit:
        cands.append((hit[2], f"PriceCharting {hit[0].get('checked')}", "https://www.pricecharting.com" + (hit[0].get("pc") or "")))
    if m:
        cands.append((m[0], f"TCGplayer {T.date}: {m[1]}", m[2]))
    v, src, link = min(cands)
    name, f = condition(re.sub(r"\([^)]*\)", " ", title))
    return v * f, name, f"{src}; Near Mint A${v:,.0f} x {f:.0%}", link, not hit, f


def pc_raw(title, cache, now, budget):
    """PriceCharting's raw price in US$ for a card only TCGplayer valued: (price, link), or None when it can't be read."""
    c = card_of(tidy(title))
    k = f"{' '.join(c['name'])}|{c['num']}|{c['tot']}|{int(c['jp'])}{int(c['rev'])}{int(c['first'])}|{int('shadowless' in title.lower())}"
    got = cache.get(k)
    if got and got["d"] >= (now - timedelta(days=PC_DAYS)).date().isoformat():
        return (got["usd"], got["u"]) if got.get("usd") else None
    if budget[0] <= 0:
        return None
    budget[0] -= 1
    try:
        url, page = pc_more.find_card(c)
        usd, _ = pc_more.value(pc_more.read_page(page), "raw")
        cache[k] = {"d": now.date().isoformat(), "usd": usd, "u": url}
    except Blocked:
        budget[0] -= 5                    # refused: a few more tries, then stop for this run
        return None
    except RuntimeError:                  # no PriceCharting page fits: don't ask again for a while
        cache[k] = {"d": now.date().isoformat()}
    except Exception:                     # network trouble: try again next run
        budget[0] -= 5
    time.sleep(1.5)
    got = cache.get(k) or {}
    return (got["usd"], got["u"]) if got.get("usd") else None


def main():
    S = load("stores.json", {})
    rate = (load("rates.json", {}).get("aud_per_unit") or {})
    usd, rate = rate.get("USD"), rate.get("NZD")
    items = [x for x in S.get("items", []) if SHOP in (x.get("url") or "") and x.get("available", True)]
    if not items or not rate or not usd:
        print("Hollowlog: no stock or no NZD rate in this scan, keeping the last results")
        return
    V = Values(load("values.json", {"cards": []}).get("cards", []))
    T = TcgPrices(load("tcg.json", {}))
    now = datetime.now(timezone.utc)
    last = load("hollowlog.json", {})
    prev, cache, budget = last.get("prices") or {}, last.get("pc") or {}, [LOOKUPS]
    cache = {k: v for k, v in cache.items() if v.get("d", "") >= (now - timedelta(days=PC_DAYS)).date().isoformat()}
    prices, out, valued = {}, [], 0
    for x in items:
        i, p = x["id"].rsplit("-", 1)[-1], float(x["price"])
        # [price now, price before the last change, day it changed]
        o = prev.get(i)
        prices[i] = r = ([p, o[0], now.date().isoformat()] if o[0] != p else o) if o else [p, None, None]
        got = value(x["title"], V, T, now)
        if not got:
            continue
        valued += 1
        v, cond, src, link, lone, f = got
        a = p * rate
        if a > UNDER * v or v - a < MIN_SAVE:
            continue
        if lone:
            pr = pc_raw(x["title"], cache, now, budget)
            if pr:
                lone = False
                if pr[0] * usd * f < v:
                    v, src, link = pr[0] * usd * f, f"PriceCharting {now.date()}; Near Mint A${pr[0] * usd:,.0f} x {f:.0%}", pr[1]
                if a > UNDER * v or v - a < MIN_SAVE:
                    continue
        post = float(x.get("post") or 0)
        since = (now - timedelta(days=NEW_DAYS)).date().isoformat()
        out.append({"t": x["title"], "u": x["url"], "nz": p, "a": round(a), "v": round(v), "cond": cond, "src": src, "pc": link,
                    "solo": a + post <= UNDER * v and not lone, "lone": lone, "new": (x.get("listed") or "") >= since, "listed": x.get("listed"),
                    "cut": r[1] if r[1] and r[1] > p and (r[2] or "") >= since else None})
    out.sort(key=lambda r: (not r["solo"], not (r["new"] or r["cut"]), r["a"] - r["v"]))
    json.dump({"generated": now.isoformat(timespec="minutes"), "scan": S.get("generated"), "rate": rate, "stock": len(items),
               "valued": valued, "post": 25, "items": out, "prices": prices, "pc": cache},
              open(os.path.join(HERE, "hollowlog.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    solo, fresh = [r for r in out if r["solo"]], [r for r in out if r["new"] or r["cut"]]
    print(f"Hollowlog: {len(items)} in stock, {valued} valued, {len(out)} under value ({len(solo)} pay on their own, {len(fresh)} new or cut)")
    p = os.path.join(HERE, "digest.md")
    if os.path.exists(p):
        d = open(p, encoding="utf-8").read().split("\n" + HEAD)[0].rstrip()
        rows = list({r["u"]: r for r in solo + fresh}.values())[:8]
        L = ["", "", HEAD, f"{len(out)} of {valued} valued cards; {len(solo)} worth buying on their own after about A$25 post. Check the photos first. "
             "[All of them](https://rainbowtcg.github.io/ebay-feed/hollowlog.html)"]
        L += [f"- **A${r['a']}** (value ~A${r['v']}) [{r['t']}]({r['u']}) · condition {r['cond']}" + (" · new" if r["new"] else "")
              + (f" · cut from NZ${r['cut']:g}" if r["cut"] else "") + (" · price unconfirmed" if r["lone"] else "" if r["solo"] else " · bundle only") for r in rows]
        open(p, "w", encoding="utf-8").write(d + "\n".join(L) + "\n")


if __name__ == "__main__":
    main()
