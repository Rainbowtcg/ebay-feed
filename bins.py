"""Every older Pokemon single on Buy It Now in Australia, whatever its title says, for the Buy now tab of best.html.

The daily feed keeps a raw card only when its title or condition field says Near Mint, and eBay hands back 200 results a search.
This walks through the older sets one group at a time (about 150 to 300 eBay calls, once a day), prices each card, and keeps:
  price   delivered for 80% or less of the cautious value
  grade   breaks even at a PSA 7 and makes A$100+ at a PSA 8, after grading and fees
Each finalist's page is read (played copies dropped) and its photo compared with its title (reprints and wrong cards dropped).
Read only: it never bids, buys or contacts anyone.
"""
import json, os, re, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

import auctions as au
import ebay_search as es
import quota
from bestbuys import JPT, PLAYED_CC, RAW_OK, STALE, STALE_DAYS, THIN, advice, load, num, odd_value, save, wrong_print
from enrich import AU_GRADER, AU_RESALE, CLASSIC, GRADE_COST, MODERN, OTHER_SLAB, PLAYED_T, SELL_KEEP, SLAB, SV_MEP, TcgPrices, Values, base_g, corrections, search_words, with_tcg

MAX_CALLS = int(os.environ.get("BINS_CALLS", "600"))
WORLDS = re.compile(r"world\s*(series|championship)|\bWCD\b|championship deck", re.I)     # tournament deck copies: a different back, worth little
OTHER_LANG = re.compile(r"\b(portuguese|russian|italian|german|french|spanish|dutch|polish|korean|chinese) (card|version|language|edition|print)|\bpt\.\s?nm\b", re.I)
VER = 3                              # raise this to make the next look sweep again straight away
CHECKS, PAGES = 200, 12      # most cheap ones turn out to be played on their own page, so read a lot of pages
SETS = ['"base set"', "jungle,fossil", '"team rocket","legendary collection"', '"gym heroes","gym challenge"', '"neo genesis","neo discovery"', '"neo revelation","neo destiny"',
        "expedition,aquapolis,skyridge", '"ruby sapphire","ruby & sapphire",sandstorm,dragon', '"magma aqua","hidden legends","firered leafgreen",firered', '"rocket returns",deoxys,emerald',
        '"unseen forces","delta species","legend maker"', '"holon phantoms","crystal guardians","dragon frontiers","power keepers"', '"mysterious treasures","secret wonders","great encounters"',
        '"majestic dawn","legends awakened",stormfront', 'platinum,"rising rivals","supreme victors",arceus', 'heartgold,soulsilver,unleashed,undaunted,triumphant', '"call of legends","black & white","black white"',
        '"noble victories","next destinies","dark explorers","dragons exalted"', '"boundaries crossed","plasma storm","plasma freeze","plasma blast"', '"legendary treasures","radiant collection",generations',
        'flashfire,"furious fists","phantom forces"', '"primal clash","roaring skies","ancient origins"', 'breakthrough,breakpoint,"fates collide","steam siege"', '"black star promo"', '"southern island","southern islands"',
        '"lv.x","lv x",prime,"gold star",shining', "wotc,wizards", "1999,2000,2001", "2002,2003,2004,2005", "2006,2007,2008,2009", "2010,2011,2012,2013", "2014,2015,2016"]
JP = ['"old back"', "vending,carddass", "1996,1997,1998,1999", "2000,2001,2002,2003", "2004,2005,2006,2007,2008", "2009,2010,2011,2012,2013,2014,2015,2016", '"1st edition"']


def page(tok, q, offset):
    u = es.API + "/buy/browse/v1/item_summary/search?" + urllib.parse.urlencode({
        "q": q, "limit": "200", "offset": str(offset), "sort": "newlyListed", "category_ids": es.CATEGORY,
        "filter": "itemLocationCountry:AU,buyingOptions:{FIXED_PRICE},price:[12..1000],priceCurrency:AUD"})
    r = urllib.request.Request(u, headers={"Authorization": "Bearer " + tok, "X-EBAY-C-MARKETPLACE-ID": "EBAY_AU", "X-EBAY-C-ENDUSERCTX": "contextualLocation=country=AU,zip=2000"})
    with urllib.request.urlopen(r, timeout=30) as h:
        return json.load(h)


def main():
    now = datetime.now(timezone.utc)
    old = load("bins.json", {})
    if old.get("at") and "--force" not in sys.argv and (now - datetime.fromisoformat(old["at"].replace("Z", "+00:00"))).total_seconds() < 20 * 3600 and old.get("v") == VER:
        print("bins: done less than 20 hours ago")
        return
    tok = es.token(os.environ["EBAY_CLIENT_ID"], os.environ["EBAY_CLIENT_SECRET"])
    MAX = min(MAX_CALLS, quota.spare(tok, "buy now", MAX_CALLS) - 150)      # 150 left for the auction sweep
    if MAX < 300:
        print("bins: saving eBay calls for the morning feed, trying again later")
        return
    items, calls, big = {}, 0, []
    # page 1 of every group, then page 2 and so on, so a call limit never leaves a set out altogether
    live = [f"pokemon ({s})" for s in SETS] + [f"pokemon japanese ({s})" for s in JP]
    assert all(len(q) <= 100 for q in live), [q for q in live if len(q) > 100]
    for k in range(PAGES):
        for q in list(live):
            if calls >= MAX - CHECKS:
                break
            try:
                res = page(tok, q, 200 * k)
            except Exception as e:
                print("bins: search failed", q[:50], e, file=sys.stderr)
                if getattr(e, "code", None) == 429:
                    print("bins: eBay's daily calls ran out, keeping the last sweep")
                    return
                live.remove(q)
                continue
            calls += 1
            its = res.get("itemSummaries") or []
            if k == 0:
                big.append((res.get("total") or 0, q))
            for it in its:
                i = it.get("legacyItemId") or ((it.get("itemId") or "").split("|") + ["", ""])[1]
                if i:
                    items[i] = it
            if len(its) < 200:
                live.remove(q)
            time.sleep(0.12)
    print("bins:", len(items), "listings from", calls, "searches; biggest groups:", sorted(big, reverse=True)[:6], "; not finished:", len(live))
    V, T = Values(load("values.json", {"cards": []})["cards"]), TcgPrices(load("tcg.json", {}))
    sus = {(c.get("label"), c.get("grade")) for c in load("values_suspect.json", {}).get("cards", [])}
    CK, H = load("best_check.json", {}), load("history.json", {"ids": {}})["ids"]
    pc = C = None
    try:
        import photocheck as pc
        C = pc.Cards()
    except Exception as e:
        print("bins: no photo check:", str(e)[:100], file=sys.stderr)
    CORR = corrections()
    blind = []                                           # cards we have no price for, to see what values to add next
    why, rows, READ, bad = {}, [], old.get("read", {}), {}

    def out(k):
        why[k] = why.get(k, 0) + 1
    for i, it in items.items():
        t = it.get("title") or ""
        if (CORR.get(i) or "") or WORLDS.search(t) or es.reprint_hit(t) or es.JUNK.search(t) or it.get("itemGroupHref") or it.get("itemGroupType"):
            out("reprint, lot or several options")
            continue
        if MODERN.search(t) or SV_MEP.search(t) or au.NEW_SETS.search(t) or au.NEW_CARD.search(t):
            out("modern")
            continue
        raw = not SLAB.search(t)
        if OTHER_SLAB.search(t) or AU_GRADER.search(t) or raw and (PLAYED_T.search(re.sub(r"\bHP\s?\d+|\d+\s?HP\b", "", t)) or es.PLAYED.search(t)):
            out("played or another grader")
            continue
        if (CK.get(i) or {}).get("bad") or (CK.get(i) or {}).get("gone"):
            out("page says played")
            continue
        try:
            val = with_tcg(V.find(t, raw), t, raw, T)
        except Exception:
            val = None
        if not val:
            out("no value on file")
            p = num((it.get("price") or {}).get("value"))
            if raw and p >= 30:
                blind.append([round(p), t[:110], i])
            continue
        c, g, v = val
        gv, thin = c["g"], c.get("thin") or []
        price, sh = num((it.get("price") or {}).get("value")), ((it.get("shippingOptions") or [{}])[0].get("shippingCost") or {}).get("value")
        pl = price + (num(sh) if sh not in (None, "") else 0)
        if au.SIDE.search(c["label"]) or (c["label"], g) in sus or v < 40 or odd_value(gv, base_g(g)) or wrong_print({"t": t, "lab": c["label"], "v": v, "g": g, "photo": None, "pl": pl}):
            out("cheap card, reprint twin or doubtful value")
            continue
        try:
            vage = (now.date() - datetime.fromisoformat(c["checked"]).date()).days
        except Exception:
            vage = 0
        f = AU_RESALE * (THIN if base_g(g) in thin else 1) * (STALE if vage > STALE_DAYS else 1)
        if not c.get("checked"):
            f *= 0.5 if JPT.search(t) or re.search("reverse", c["label"], re.I) else 0.8
        fair = v * f
        at = lambda k: gv[k] * SELL_KEEP * (THIN if k in thin else 1) * (STALE if vage > STALE_DAYS else 1) - GRADE_COST - pl if gv.get(k) else None
        a7, a8 = (at("PSA 7"), at("PSA 8")) if raw else (None, None)
        if raw and gv.get("PSA 8") and gv["PSA 8"] > 12 * v:
            a7 = a8 = None                                  # a spread that wide is usually a mismatched value
        cheap = pl <= 0.8 * fair and fair - pl >= 20
        grade = a7 is not None and a8 is not None and a7 >= 0 and a8 >= 100
        steep = pl < 0.35 * v                           # nearly always the wrong card: kept only if the photo proves the title
        if steep and not raw:
            out("slab far too cheap: wrong value")
            continue
        if READ.get(i) == round(pl):                    # its page was read before at this price and it was no good
            out("page read before: played or wrong card")
            continue
        if not cheap and not grade:
            out("fair or dear")
            continue
        r = {"id": i, "t": t[:120], "u": f"https://www.ebay.com.au/itm/{i}", "cc": "AU", "s": (it.get("seller") or {}).get("username"), "fb": (it.get("seller") or {}).get("feedbackPercentage"),
             "g": g, "v": v, "lab": re.sub(r"\s+", " ", c["label"])[:80], "fair": round(fair), "pl": round(pl), "gap": round(fair - pl), "bid": price, "post": sh, "raw": raw,
             "a7": round(a7) if a7 is not None else None, "a8": round(a8) if a8 is not None else None, "bo": 1 if "BEST_OFFER" in (it.get("buyingOptions") or []) else 0,
             "steep": steep, "cheap": cheap, "grade": grade, "tcg": 0 if c.get("checked") else 1, "thin": 1 if base_g(g) in thin else 0, "vage": vage, "sw": search_words(c),
             "img": (it.get("image") or {}).get("imageUrl"), "made": it.get("itemCreationDate"), "known": 1 if i in H else 0,
             "twin": 1 if raw and any(CLASSIC.get(f"{int(a)}/{int(b)}", "\0") in t.lower() for a, b in re.findall(r"\b(\d{1,3})\s*/\s*(\d{2,3})\b", t)) else 0}
        r["score"] = max(fair - pl if cheap else 0, 0.35 * a8 + 0.65 * a7 if grade else 0) * (0.6 if r["tcg"] else 1) * (0.7 if r["thin"] else 1)
        rows.append(r)
    rows.sort(key=lambda r: -r["score"])
    keep, wrong, said = [], [], {}
    for r in rows[:CHECKS]:
        cond, it = "", {}
        try:
            it = es.get_item(tok, r["id"])
            calls += 1
        except Exception:
            out("gone")
            continue
        asp = es.aspects(it)
        cond = asp.get("card condition") or next((b for a, b in asp.items() if "condition" in a), "")
        if "OUT_OF_STOCK" in [a.get("estimatedAvailabilityStatus") for a in it.get("estimatedAvailabilities") or []]:
            out("gone")
            continue
        if r["raw"] and (PLAYED_CC.search(cond) and not RAW_OK.search(cond) or (au.DAMAGE if RAW_OK.search(cond) else es.PLAYED).search(es.page_text(it))):
            out("page says played")
            bad[r["id"]] = r["pl"]
            said[cond[:40] or "nothing in the condition field"] = said.get(cond[:40] or "nothing in the condition field", 0) + 1
            continue
        lang = asp.get("language") or ""
        if lang and not re.search("english|japanese", lang, re.I) or OTHER_LANG.search(es.page_text(it)):
            out("another language: worth less than the English card")
            bad[r["id"]] = r["pl"]
            continue
        if es.REPRINT_SET.search(asp.get("set", "")) and not es.REPRINT_SET.search(r["t"]):
            out("page says reprint set")
            continue
        pro, con = [], []
        if r["raw"] and pc and C:
            seen = au.look(pc, C, r, it)
            if seen[0] == "no":
                out("photo shows another card")
                bad[r["id"]] = r["pl"]
                wrong.append({"t": r["t"], "u": r["u"], "why": "photo shows " + seen[1]})
                continue
            if r["steep"] and seen[0] != "yes":
                out("far too cheap and the photo doesn't prove it")
                bad[r["id"]] = r["pl"]
                continue
            (pro if seen[0] == "yes" else con).append("photo matches the card in the title" if seen[0] == "yes" else "photo check couldn't confirm the card")
        if r["steep"]:
            if not pc or not C:
                continue
            con.append("very cheap for this card: check for damage, a stamp or a fake")
        if r["raw"]:
            (pro if RAW_OK.search(cond) else con).append("eBay condition field says Near Mint" if RAW_OK.search(cond) else "no condition given: check the photos closely")
        if r["a7"] is not None:
            sg = lambda n: ("+" if n >= 0 else "−") + f"A${abs(n):,}"
            pro.append(f"graded, after all costs: PSA 7 {sg(r['a7'])}, PSA 8 {sg(r['a8'])}" if r["a8"] is not None else f"graded, after all costs: PSA 7 {sg(r['a7'])}")
        if not r["known"]:
            pro.append("your daily feed has never picked this listing up")
        days = None
        if r["made"]:
            days = (now - datetime.fromisoformat(r["made"].replace("Z", "+00:00"))).days
            if days >= 14:
                con.append(f"listed {days} days ago: look for the reason it hasn't sold")
        if r["twin"]:
            con.append("an anniversary reprint shares this number: look for a 25 or 30 stamp beside the picture")
        if r["tcg"]:
            con.append("value is TCGplayer's alone and can run high: check sold copies")
        if r["thin"]:
            con.append("value rests on few sales")
        if r["vage"] > STALE_DAYS:
            con.append(f"value last checked {r['vage']} days ago: look at recent sales")
        if num(r["fb"], 100) < 98:
            con.append("seller has no feedback yet" if num(r["fb"]) == 0 else f"seller feedback {r['fb']}%")
        if r["post"] in (None, ""):
            con.append("postage not shown")
        n = len([k for k in con if not k.startswith("postage")])
        r.pop("img", None)
        r.update(pro=pro, con=con, look=advice(r["t"], r["g"]), tier=1 if not n else 2 if n == 1 else 3, resale=0, age=days)
        keep.append(r)
    READ = {i: p for i, p in {**READ, **bad}.items() if i in items}
    print("bins: condition on the played ones:", sorted(said.items(), key=lambda x: -x[1])[:12])
    save("bins_unpriced.json", sorted(blind, reverse=True)[:4000])
    save("bins.json", {"v": VER, "read": READ, "at": now.strftime(au.Z), "looked": len(items), "why": why, "items": keep, "wrong": wrong})
    print(f"bins: {len(items)} looked at, {len(rows)} worth a look, {len(keep)} kept, {sum(not r['known'] for r in keep)} never in the feed, {len(wrong)} wrong photo; {calls} calls; {why}")


if __name__ == "__main__":
    main()
