"""Soccer watch: phone alerts for new autographs and low-numbered cards of the players in watched_soccer.txt, at or under a limit.

  python soccerwatch.py           eBay AU, plus Japan and China once an hour, plus Australian shops' own websites
  python soccerwatch.py --quick   eBay AU only (every 5 minutes; skipped overnight, when the half-hourly look is enough)

Shops change prices far more slowly than eBay sellers, and checking them costs no eBay calls, so they are read even when the
day's eBay calls have run out. Auctions are only reported in their last 12 hours, when the price means something.
Each autograph is marked on-card, sticker or unknown (see ink()), and on-card ones come first in an alert.
State lives in soccer.json. Read only: it never bids, buys or contacts anyone."""
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "soccer.json")
CATEGORY = "261328"                       # Sports Trading Card Singles
AUC_HOURS = 12
SHOP_POST = 2
AUTO = re.compile(r"\b(autos?|autograph(s|ed)?|signed|signature|sign)\b|サイン", re.I)
SEASON = re.compile(r"\b(?:20)?(\d\d)\s*[/-]\s*(?:20)?(\d\d)\b")
SERIAL = re.compile(r"/\s*#?\s*(\d{1,4})\b|\blimited to (\d{1,4})\b|\bnumbered (?:to|out of) (\d{1,4})\b", re.I)
SLABBED = re.compile(r"\b(psa|bgs|sgc|cgc|tag|beckett|graded)(?=\b|\d)", re.I)
TEN = re.compile(r"\b(psa|bgs|sgc|cgc|tag|beckett)\D{0,14}10\b", re.I)
BAD = re.compile(r"\b(posters?|framed?|jersey(?! (relic|patch))|shirt|photos?|photograph|print|canvas|custom|reprint|proxy|facsimile|replica|digital|lots?|bundle|"
                 r"choose|pick|you pick|break|breaks|spot|mystery|stickers?|match attax|damaged|creased|box|pack)\b", re.I)


ON_CARD = re.compile(r"\bon[- ]?card\b(?! (stock|number|back))|\bhard[- ]?signed\b|\b(not|no|non)[- ](a )?stickers?\b", re.I)
STICKER = re.compile(r"(?<!not )(?<!not a )(?<!no )(?<!non )(?<!non-)\bsticker[- ]?(autos?|autographs?|signatures?|signed)\b|\b(autos?|autographs?|signed)( is)? (on|on a) sticker\b", re.I)
ON_CARD_EXTRA = 1.25                      # an on-card autograph may cost this much more than the limit in watched_soccer.txt
ORDER = {"on-card": 0, "unknown": 1, "not signed": 2, "sticker": 3}


def ink_sets():
    out = []
    for l in open(os.path.join(HERE, "autoink.txt"), encoding="utf-8"):
        if l.strip() and not l.startswith("#"):
            p, yes, no, kind, why = [x.strip() for x in l.split(" | ")]
            out.append((re.compile(p, re.I), re.compile(yes, re.I), None if no == "-" else re.compile(no, re.I), kind, why))
    return out


def words(text):
    on, st = bool(ON_CARD.search(text or "")), bool(STICKER.search(text or ""))
    return "on-card" if on and not st else "sticker" if st and not on else None


def ink(title, page="", field=""):
    """(on-card / sticker / unknown / not signed, why). What the seller writes in the title or description counts first, then what
    photos of the same set showed (autoink.txt), then eBay's "Autograph Format" box, which sellers often fill in without looking.
    When the seller's words and the photos disagree it stays unknown."""
    if not AUTO.search(title):
        return "not signed", ""
    said = words(title) or words(page)
    seen = next(((k, why) for p, yes, no, k, why in ink_sets() if p.search(title) and yes.search(title) and not (no and no.search(title))), None)
    f = field.lower()
    box = "sticker" if re.search("sticker|label", f) else "on-card" if re.search(r"hard|on[- ]card", f) else None
    if said and seen and said != seen[0]:
        return "unknown", f"seller says {said}, but other copies looked {seen[0]}"
    if said:
        return said, "seller says so"
    if seen:
        return seen[0], f"likely: {seen[1]}" + (f"; the seller's details say {box}" if box and box != seen[0] else "")
    if box == "sticker":
        return box, "from the seller's details"
    if box:                                    # 1 Jan 2027: three of the four "Hard Signed" boxes that could be checked were on sticker cards
        return "unknown", "the seller's details say on-card, but that box is often wrong; ask for a close photo"
    return "unknown", "ask for a photo tilted under a light"


EXTRA_NOTE = " (25% more for on-card)"


def limit(cap, kind):
    return round(cap * ON_CARD_EXTRA, 2) if kind[0] == "on-card" else cap


def mark(k):
    return "" if k[0] == "not signed" else f"**{k[0].upper()}** ({k[1]})  \n  "


def players():
    out = []
    for l in open(os.path.join(HERE, "watched_soccer.txt"), encoding="utf-8"):
        l = l.strip()
        if not l or l.startswith("#"):
            continue
        name, q, rx, a, n, g = [x.strip() for x in l.split(" | ")]
        nums = [[float(v) for v in x.split(",")] for x in (a, n, g)]
        out.append(dict(name=name, q=q, rx=re.compile(rx, re.I), auto=nums[0], num=nums[1], slab=nums[2]))
    return out


def serial(t):
    """How many copies exist, from the title (04/10, /99, 1/1), or None. Seasons such as 2025-26 or 25/26 don't count."""
    t = re.sub(r"[≈~=]\s*1\s*/\s*1(?!\d)", " ", t)      # "50/50≈1/1" is a sales pitch for the last of 50, not a one-off
    t = SEASON.sub(lambda m: " " if (int(m[1]) + 1) % 100 == int(m[2]) else m[0], t)
    n = [int(next(g for g in m.groups() if g)) for m in SERIAL.finditer(t)]
    n = [x for x in n if x > 0]
    return min(n) if n else None


def classify(t, who):
    """(player, what it is, most to pay) or None when the title isn't one of the wanted cards."""
    if BAD.search(STICKER.sub(" auto ", ON_CARD.sub(" ", t))):       # "sticker auto" and "not a sticker" describe the signature, not the item
        return None
    for p in who:
        if not p["rx"].search(t):
            continue
        n, auto, slab = serial(t), bool(AUTO.search(t)), bool(SLABBED.search(t))
        tier = 4 if n is None or n > 99 else 0 if n <= 10 else 1 if n <= 25 else 2 if n <= 50 else 3
        if auto:
            cap = p["auto"][tier]
            if slab:
                cap = max(cap, p["slab"][1 if TEN.search(t) else 0])
        elif tier < 4:
            cap = p["num"][tier]
        else:
            return None
        what = ("graded " if slab else "") + ("autograph" if auto else "not signed") + (f", numbered to {n}" if n else "")
        return p["name"], what, cap
    return None


def ebay(st, who, countries, now):
    import ebay_search as es
    import quota
    from feedlib import land_aud, landed_aud
    tok = es.token(os.environ["EBAY_CLIENT_ID"], os.environ["EBAY_CLIENT_SECRET"])
    if quota.spare(tok, "just listed", 40) < 40:
        print("soccer watch: no eBay calls to spare, shops only")
        return []
    found, seen = [], st.setdefault("ebay", {})
    q = "(" + ",".join(p["q"] for p in who) + ")"
    for c in countries:
        try:
            its = es.search(tok, q, c, category=CATEGORY, sort="newlyListed").get("itemSummaries") or []
        except Exception as e:
            print("soccer watch: eBay search failed:", c, str(e)[:120])
            continue
        n = 0
        for it in its:
            t = it.get("title") or ""
            i = it.get("legacyItemId") or ((it.get("itemId") or "").split("|") + ["", ""])[1]
            k = classify(t, who)
            if not i or not k or es.reprint_hit(t) or it.get("itemGroupHref"):
                continue
            n += 1
            opts = it.get("buyingOptions") or []
            auc = "AUCTION" in opts and "FIXED_PRICE" not in opts
            end = it.get("itemEndDate")
            if auc and not (end and datetime.fromisoformat(end.replace("Z", "+00:00")) - now < timedelta(hours=AUC_HOURS)):
                continue
            pr = (it.get("currentBidPrice") if auc else None) or it.get("price") or it.get("currentBidPrice") or {}
            sh = (it.get("shippingOptions") or [{}])[0].get("shippingCost") or {}
            x = {"price": pr.get("value"), "currency": pr.get("currency"), "post": sh.get("value"), "postCurrency": sh.get("currency"),
                 "options": opts, "country": (it.get("itemLocation") or {}).get("country") or c}
            p = land_aud(x)
            if not p or x["country"] in ("US", "GB", "CA"):
                continue
            pl, old = round(landed_aud(x, p), 2), (seen.get(i) or [None])[0]
            if old is not None and (auc or pl > old * 0.9):
                seen[i][1] = f"{now:%Y-%m-%d}"
                continue
            seen[i] = [pl, f"{now:%Y-%m-%d}"]
            offer = "BEST_OFFER" in opts
            slack, page, field = 1.15 if offer else 1, "", ""     # a little over still counts when the seller takes offers
            kind = ink(t)
            if kind[0] != "not signed" and pl <= k[2] * slack * ON_CARD_EXTRA:     # the page can settle on-card or sticker, and so the limit
                try:
                    it2 = es.get_item(tok, i)
                    page, field = re.sub(r"<[^>]+>", " ", it2.get("description") or ""), es.aspects(it2).get("autograph format", "")
                    kind = ink(t, page, field)
                except Exception as e:
                    print("soccer watch: listing page not read:", i, str(e)[:80])
            cap = limit(k[2], kind)
            if pl > cap * slack:
                print(f"soccer watch: A${pl:,.0f} is over A${cap:,.0f} ({kind[0]}): {t[:80]}")
                continue
            when = f", ends {datetime.fromisoformat(end.replace('Z', '+00:00')).astimezone(ZoneInfo('Australia/Sydney')):%a %I:%M%p}" if auc else ""
            found.append(dict(ink=kind[0], t=f"{'on-card ' if kind[0] == 'on-card' else ''}{k[0]} A${pl:,.0f}{' (sticker)' if kind[0] == 'sticker' else ''}", line=(
                f"- **{k[0]}** ({k[1]}): {t[:110]}  \n  {mark(kind)}{f'price drop from A${old:,.0f}, ' if old else ''}{'auction, now ' if auc else ''}**A${pl:,.2f}** delivered"
                f"{'' if sh.get('value') not in (None, '') else ' (post is a guess)'}{when}{', takes offers' if offer else ''}; most to pay A${cap:,.0f}{EXTRA_NOTE if cap > k[2] else ''}; "
                f"{x['country']}, {(it.get('seller') or {}).get('username') or '?'} ({(it.get('seller') or {}).get('feedbackPercentage') or '?'}%)  \n  https://www.ebay.com.au/itm/{i}")))
        print(f"soccer watch: {c}: {len(its)} listings, {n} autographs or numbered")
    cut = f"{now - timedelta(days=60):%Y-%m-%d}"
    st["ebay"] = {i: v for i, v in seen.items() if v[1] >= cut}
    return found


def suggest(domain, q):
    import store_scan as S
    u = f"https://{domain}/search/suggest.json?" + urllib.parse.urlencode(
        {"q": q, "resources[type]": "product", "resources[limit]": "10", "resources[options][unavailable_products]": "hide"})
    return S.get(u, tries=3)["resources"]["results"].get("products") or []     # waits when a shop says "slow down"


def find_shops(st, now):
    """Which of the shops in shops.txt sell soccer singles at all: four are tried each look, each again after two weeks.
    (Asking them all at once gets "too many requests": Shopify counts one computer's visits across all its shops.)"""
    tried, old = st.setdefault("tried", {}), f"{now - timedelta(days=14):%Y-%m-%d}"
    st.pop("shops_at", None); st.pop("shops_tried", None)
    doms = []
    for l in open(os.path.join(HERE, "shops.txt"), encoding="utf-8"):
        f = [x.strip() for x in l.split("#")[0].split("|")]
        if len(f) >= 4 and f[3] == "shopify" and f[2] in ("AU", "NZ") and "/" not in f[0] and (tried.get(f[0]) or [""])[0] < old:
            doms.append((f[0], f[2]))
    keep = {d[0]: d[1] for d in st.get("shops") or []}
    keep.setdefault("cherrycollectables.com.au", "AU")
    for d, cc in doms[:4]:
        time.sleep(4)
        try:
            hits = [p["title"] for p in suggest(d, "topps chrome uefa rookie")]
            n = sum(bool(re.search(r"topps|panini|prizm|merlin", h, re.I) and re.search(r"soccer|uefa|premier league|epl|liverpool|fifa|merlin", h, re.I)
                         and not re.search(r"\b(box|pack|tin|blaster|case|break)\b", h, re.I)) for h in hits)
        except Exception as e:
            n = -1
            print("soccer watch: shop not read:", d, str(e)[:60])
        tried[d] = [f"{now:%Y-%m-%d}", n]
        if n > 0:
            keep[d] = cc
        elif n == 0 and d != "cherrycollectables.com.au":
            keep.pop(d, None)
    st["shops"] = sorted([d, c] for d, c in keep.items())


def shops(st, who, now):
    found, seen = [], st.setdefault("shop", {})
    for dom, cc in st.get("shops") or [["cherrycollectables.com.au", "AU"]]:
        live, ok = {}, True
        for p in who:
            for extra in ("", " auto", " merlin", " prizm") if "cherry" in dom else ("",):
                try:
                    for r in suggest(dom, p["q"] + extra):
                        if r.get("available") and p["rx"].search(r.get("title") or ""):
                            live[f"{dom}:{r['id']}"] = r
                except Exception as e:
                    ok = False
                    print("soccer watch: shop failed:", dom, str(e)[:80])
                    break
                time.sleep(3)
        st.setdefault("read", {})[dom] = [f"{now:%Y-%m-%d %H:%M}", len(live), "ok" if ok else "cut short"]
        for i, r in live.items():
            t, k = r["title"], classify(r["title"], who)
            if not k:
                continue
            price = float(r.get("price") or 0) * (0.91 if cc == "NZ" else 1)
            old = seen.get(i)
            if old and old.get("in") and price > old["p"] * 0.9:
                old["at"] = f"{now:%Y-%m-%d}"
                continue
            back = bool(old and not old.get("in"))
            drop = old["p"] if old and old.get("in") else None
            seen[i] = {"p": round(price, 2), "in": 1, "at": f"{now:%Y-%m-%d}", "t": t[:110]}
            kind = ink(t, re.sub(r"<[^>]+>", " ", r.get("body") or ""))
            cap = limit(k[2], kind)
            if price + SHOP_POST > cap:
                print(f"soccer watch: {dom} A${price:,.0f} is over A${cap:,.0f}: {t[:80]}")
                continue
            found.append(dict(ink=kind[0], t=f"{'on-card ' if kind[0] == 'on-card' else ''}{k[0]} A${price:,.0f} at {dom}{' (sticker)' if kind[0] == 'sticker' else ''}", line=(
                f"- **{k[0]}** ({k[1]}): {t[:120]}  \n  {mark(kind)}{'back in stock, ' if back else ''}{f'price drop from A${drop:,.2f}, ' if drop else ''}**A${price:,.2f}** plus post"
                f"; most to pay A${cap:,.0f}{EXTRA_NOTE if cap > k[2] else ''}; shop website, not eBay  \n  https://{dom}{(r.get('url') or '').split('?')[0]}")))
        if ok:                                     # not in stock any more: a restock is news again
            for i, v in seen.items():
                if i.startswith(dom + ":") and i not in live and v.get("in"):
                    v["in"] = 0
    return found


def alert(found):
    found = sorted(found, key=lambda f: ORDER[f["ink"]])       # on-card first, stickers last
    who = os.environ.get("ALERT_MENTION", "Rainbowtcg")
    more = f" +{len(found) - 1} more" if len(found) > 1 else ""
    r = subprocess.run(["gh", "issue", "create", "--title", f"Soccer: {found[0]['t'][:80]}{more}", "--body",
                        f"@{who} New Liverpool card under its limit. Check the photos and sold prices first.\n\n" + "\n".join(f["line"] for f in found[:15])],
                       capture_output=True, text=True, timeout=120)
    print(r.stdout.strip() or r.stderr.strip())
    return r.returncode == 0


def main():
    now, quick = datetime.now(timezone.utc), "--quick" in sys.argv
    if quick and now.astimezone(ZoneInfo("Australia/Sydney")).hour < 6:
        return
    try:
        st = json.load(open(STATE, encoding="utf-8"))
    except Exception:
        st = {}
    was, who, found = json.dumps(st, sort_keys=True), players(), []
    import pause
    # one shops round is about 90 requests, and Shopify counts them together with the shop scan's: every three hours, not every look
    if not quick and not pause.paused("shops") and st.get("shops_read", "") <= (now - timedelta(minutes=175)).isoformat():
        st["shops_read"] = now.isoformat()
        for f in (lambda: shops(st, who, now), lambda: find_shops(st, now) or []):
            try:
                found += f()
            except Exception as e:
                print("::warning::soccer shops failed:", str(e)[:200])
    far = not quick and st.get("far_at", "") <= (now - timedelta(minutes=55)).isoformat()
    try:
        found += ebay(st, who, ["AU"] + (["JP", "CN"] if far else []), now)
        if far:
            st["far_at"] = now.isoformat()
    except Exception as e:
        print("::warning::soccer eBay look failed:", str(e)[:200])
    if found and os.environ.get("ALERT_ISSUE") == "1":
        if not alert(found):
            return                                 # not sent: state isn't saved, so the next look tries again
        open(os.path.join(HERE, ".found"), "w").close()
    if json.dumps(st, sort_keys=True) != was:
        json.dump(st, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=0, sort_keys=True)
    print(f"soccer watch: {len(found)} to report")


if __name__ == "__main__":
    main()
