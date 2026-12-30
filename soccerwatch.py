"""Soccer watch: phone alerts for new autographs and low-numbered cards of the players in watched_soccer.txt, at or under a limit.

  python soccerwatch.py           eBay AU, plus Japan and China once an hour, plus Australian shops' own websites
  python soccerwatch.py --quick   eBay AU only (every 5 minutes; skipped overnight, when the half-hourly look is enough)

Shops change prices far more slowly than eBay sellers, and checking them costs no eBay calls, so they are read even when the
day's eBay calls have run out. Auctions are only reported in their last 12 hours, when the price means something.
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
    t = SEASON.sub(lambda m: " " if (int(m[1]) + 1) % 100 == int(m[2]) else m[0], t)
    n = [int(next(g for g in m.groups() if g)) for m in SERIAL.finditer(t)]
    n = [x for x in n if x > 0]
    return min(n) if n else None


def classify(t, who):
    """(player, what it is, most to pay) or None when the title isn't one of the wanted cards."""
    if BAD.search(t):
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
            if pl > k[2] * (1.15 if offer else 1):          # a little over still counts when the seller takes offers
                print(f"soccer watch: A${pl:,.0f} is over A${k[2]:,.0f}: {t[:80]}")
                continue
            when = f", ends {datetime.fromisoformat(end.replace('Z', '+00:00')).astimezone(ZoneInfo('Australia/Sydney')):%a %I:%M%p}" if auc else ""
            found.append(dict(t=f"{k[0]} A${pl:,.0f}", line=(
                f"- **{k[0]}** ({k[1]}): {t[:110]}  \n  {f'price drop from A${old:,.0f}, ' if old else ''}{'auction, now ' if auc else ''}**A${pl:,.2f}** delivered"
                f"{'' if sh.get('value') not in (None, '') else ' (post is a guess)'}{when}{', takes offers' if offer else ''}; most to pay A${k[2]:,.0f}; "
                f"{x['country']}, {(it.get('seller') or {}).get('username') or '?'} ({(it.get('seller') or {}).get('feedbackPercentage') or '?'}%)  \n  https://www.ebay.com.au/itm/{i}")))
        print(f"soccer watch: {c}: {len(its)} listings, {n} autographs or numbered")
    cut = f"{now - timedelta(days=60):%Y-%m-%d}"
    st["ebay"] = {i: v for i, v in seen.items() if v[1] >= cut}
    return found


def suggest(domain, q):
    import store_scan as S
    u = f"https://{domain}/search/suggest.json?" + urllib.parse.urlencode(
        {"q": q, "resources[type]": "product", "resources[limit]": "10", "resources[options][unavailable_products]": "hide"})
    return S.get(u, tries=1)["resources"]["results"].get("products") or []


def find_shops(st, now):
    """Once a week: which of the shops in shops.txt sell soccer singles at all."""
    if st.get("shops_at", "") > f"{now - timedelta(days=7):%Y-%m-%d}":
        return
    from concurrent.futures import ThreadPoolExecutor
    doms = []
    for l in open(os.path.join(HERE, "shops.txt"), encoding="utf-8"):
        f = [x.strip() for x in l.split("#")[0].split("|")]
        if len(f) >= 4 and f[3] == "shopify" and f[2] in ("AU", "NZ") and "/" not in f[0]:
            doms.append((f[0], f[2]))

    def one(d):
        try:
            hits = [p["title"] for q in ("topps chrome uefa rookie", "liverpool topps") for p in suggest(d[0], q)]
        except Exception as e:
            return d, None, str(e)[:60]
        return d, sum(bool(re.search(r"topps|panini|prizm|merlin", h, re.I) and re.search(r"soccer|uefa|premier league|epl|liverpool|fifa|merlin", h, re.I)
                           and not re.search(r"\b(box|pack|tin|blaster)\b", h, re.I)) for h in hits), ""
    with ThreadPoolExecutor(6) as ex:
        res = list(ex.map(one, doms))
    st["shops"] = [list(d) for d, n, _ in res if n] or st.get("shops") or [["cherrycollectables.com.au", "AU"]]
    st["shops_at"] = f"{now:%Y-%m-%d}"
    st["shops_tried"] = {d[0]: (n if n is not None else e) for d, n, e in res}
    print("soccer watch: shops with soccer singles:", [d[0] for d in st["shops"]])


def shops(st, who, now):
    found, seen = [], st.setdefault("shop", {})
    for dom, cc in st.get("shops") or []:
        live, ok = {}, True
        for p in who:
            for extra in ("", " auto", " chrome", " finest", " merlin", " prizm", " topps") if "cherry" in dom else ("",):
                try:
                    for r in suggest(dom, p["q"] + extra):
                        if r.get("available") and p["rx"].search(r.get("title") or ""):
                            live[f"{dom}:{r['id']}"] = r
                except Exception as e:
                    ok = False
                    print("soccer watch: shop failed:", dom, str(e)[:80])
                    break
                time.sleep(1)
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
            if price + SHOP_POST > k[2]:
                print(f"soccer watch: {dom} A${price:,.0f} is over A${k[2]:,.0f}: {t[:80]}")
                continue
            found.append(dict(t=f"{k[0]} A${price:,.0f} at {dom}", line=(
                f"- **{k[0]}** ({k[1]}): {t[:120]}  \n  {'back in stock, ' if back else ''}{f'price drop from A${drop:,.2f}, ' if drop else ''}**A${price:,.2f}** plus post"
                f"; most to pay A${k[2]:,.0f}; shop website, not eBay  \n  https://{dom}{(r.get('url') or '').split('?')[0]}")))
        if ok:                                     # not in stock any more: a restock is news again
            for i, v in seen.items():
                if i.startswith(dom + ":") and i not in live and v.get("in"):
                    v["in"] = 0
    return found


def alert(found):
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
    if not quick:
        for f in (lambda: find_shops(st, now) or [], lambda: shops(st, who, now)):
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
