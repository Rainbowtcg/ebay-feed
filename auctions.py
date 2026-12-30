"""Every Australian Pokemon card auction ending in the next four days, whatever its title says, for the Auctions tab of best.html.

The daily feed only keeps auctions whose titles give a grade or Near Mint. This reads them all (about 20 to 40 eBay calls),
prices each one like the rest of the feed, names cards from their photos when there is no card number (photoname.py), and keeps
the ones where the bid is still well under the most to pay. The finalists' eBay pages are read, and played copies dropped.

Most to pay = the higher of 70% of the cautious ungraded value, and what still breaks even if the card comes back a PSA 7
(never more than the cautious ungraded value itself, so a disappointing copy can be sold on without much loss).
Runs from fresh.yml every two to three hours, on whatever eBay calls are spare. Read only: it never bids.
"""
import json, os, re, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

import ebay_search as es
import quota
from bestbuys import JPT, PLAYED_CC, RAW_OK, THIN, advice, load, num, odd_value, save, wrong_print
from enrich import AU_GRADER, AU_RESALE, CLASSIC, GRADE_COST, MODERN, OTHER_SLAB, PLAYED_T, SELL_KEEP, SLAB, SV_MEP, TcgPrices, Values, base_g, search_words, with_tcg

HOURS, PAGES, CHECKS = 96, 40, 60
NEED, EVERY = 110, 2.3                      # fewest eBay calls worth starting with; hours between sweeps
FAR, FAR_EVERY, NB_CHECKS = 240, 11, 60      # auctions nobody has bid on: up to 10 days ahead, that longer look every 11 hours
NB_AT = 0.9                                  # an opening bid at or under 90% of the cautious value, delivered
Z = "%Y-%m-%dT%H:%M:%SZ"
# set names from 2017 on ("White Flare", "Evolving Skies"): sellers often give only the name, and the numbers collide with old cards
_sets = {re.sub(r"^[A-Za-z0-9 ]{2,6}\s*[-:]\s*", "", c[2]).lower() for c in load("tcg.json", {}).get("cards", []) if re.match(r"(ME|SV|SWSH|SM)\w*\s*[-:]", c[2])}
NEW_SETS = re.compile("|".join(re.escape(s) for s in sorted(_sets, key=len, reverse=True) if len(s) > 6) or "$^", re.I)
NEW_CARD = re.compile(r"\bV\s+\d|\bV\b.{0,6}\d{3}/\d{3}|\bradiant\b(?! coll)|\bv-?union\b", re.I)
SIDE = re.compile(r"prize pack|deck exclusive|professor program|championship|jumbo", re.I)       # prices of side printings, not of the card in the title
# sellers' boilerplate trips the general played-words list, so when the condition field says Near Mint only plain damage counts
DAMAGE = re.compile(r"\bcreas|\bdent(s|ed)?\b|\bbent\b|\btorn\b|\btear\b|water damage|(moderately|heavily|lightly) played|\bpoor\b", re.I)
HAS_NUM = re.compile(r"\d+\s*/\s*[\da-z-]+|#\s?\d+|\bno\.?\s?\d+|\b(xy|bw|sm|swsh|dp|hgss)\s?\d{2,3}\b", re.I)


def page(tok, q, start, end, offset):
    f = f"itemLocationCountry:AU,buyingOptions:{{AUCTION}},itemEndDate:[{start}..{end}]"
    u = es.API + "/buy/browse/v1/item_summary/search?" + urllib.parse.urlencode({"q": q, "limit": "200", "offset": str(offset), "sort": "endingSoonest",
                                                                                 "category_ids": es.CATEGORY, "filter": f})
    r = urllib.request.Request(u, headers={"Authorization": "Bearer " + tok, "X-EBAY-C-MARKETPLACE-ID": "EBAY_AU", "X-EBAY-C-ENDUSERCTX": "contextualLocation=country=AU,zip=2000"})
    with urllib.request.urlopen(r, timeout=30) as h:
        return json.load(h)


def look(pc, C, r, page):
    """("yes" / "no" / "unsure", what the photo shows) for the card the title claims."""
    lang = "JP" if JPT.search(r["t"]) else "EN"
    word = C.subject(r["t"])
    if not word:
        return "unsure", ""
    ids, _ = C.claimed(r["t"], lang, word)
    im = pc.fetch(re.sub(r"/s-l\d+\.", "/s-l1600.", r["img"] or ""))
    v = pc.check(im, r["t"], C, lang, word, ids) if im is not None else None
    if not v:
        return "unsure", ""
    verdict, label = pc.judge(v, C, ids, r["bid"], True, lang, r["t"])
    s = C.c[v["shown"]]
    if verdict == "match":
        return "yes", ""
    if v["sure"] and (verdict in ("cheaper", "other") or pc.SIDE_SET.search(s["set"])):
        return "no", f"{s['name']} {s['num']} ({s['set']})"
    return "unsure", label


def main():
    now = datetime.now(timezone.utc)
    end = (now + timedelta(hours=HOURS)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    tok = es.token(os.environ["EBAY_CLIENT_ID"], os.environ["EBAY_CLIENT_SECRET"])
    old = load("auctions.json", {})
    if old.get("at") and "--force" not in sys.argv and (now - datetime.fromisoformat(old["at"].replace("Z", "+00:00"))).total_seconds() < EVERY * 3600:
        print(f"auctions: done less than {EVERY} hours ago")
        return
    can = quota.spare(tok, "auctions", 260)
    if can < NEED:
        print("auctions: saving eBay calls for the morning feed, trying again later")
        return
    items, calls = {}, 0
    far = (now - (datetime.fromisoformat(old["far_at"].replace("Z", "+00:00")) if old.get("far_at") else now - timedelta(days=9))).total_seconds() / 3600 >= FAR_EVERY and can >= 200
    iso = lambda h: (now + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    windows = [("", end)] + ([(end, iso((HOURS + FAR) / 2)), (iso((HOURS + FAR) / 2), iso(FAR))] if far else [])   # eBay pages through 10,000 at most
    for start, end_, q in [(a, b, q) for a, b in windows for q in ("pokemon", "(charizard,pikachu,mewtwo,lugia,umbreon,gengar,rayquaza,dragonite) -pokemon -pokémon")]:
        for k in range(PAGES):
            try:
                res = page(tok, q, start, end_, 200 * k)
            except Exception as e:
                print("auctions: search failed, keeping the last sweep", q[:30], e, file=sys.stderr)
                return
            calls += 1
            its = res.get("itemSummaries") or []
            for it in its:
                i = it.get("legacyItemId") or ((it.get("itemId") or "").split("|") + ["", ""])[1]
                if i:
                    items[i] = it
            if k == 0:
                print("auctions:", q[:40], start[:10] or "now", "to", end_[:10], res.get("total"), "live")
            if len(its) < 200:
                break
            time.sleep(0.15)
    V, T = Values(load("values.json", {"cards": []})["cards"]), TcgPrices(load("tcg.json", {}))
    sus = {(c.get("label"), c.get("grade")) for c in load("values_suspect.json", {}).get("cards", [])}
    pc = lib = C = None
    try:
        import photocheck as pc
        import photoname as pn
        C = pc.Cards()
        lib = pn.Lib(C)
    except Exception as e:
        print("auctions: no photo naming:", str(e)[:100], file=sys.stderr)
    why, rows, t0, named = {}, [], time.time(), 0

    def out(k):
        why[k] = why.get(k, 0) + 1
    for i, it in items.items():
        t = it.get("title") or ""
        if es.reprint_hit(t) or es.JUNK.search(t):
            out("reprint, lot or pick-your-own")
            continue
        if MODERN.search(t) or SV_MEP.search(t) or NEW_SETS.search(t) or NEW_CARD.search(t):
            out("modern")
            continue
        if OTHER_SLAB.search(t) or AU_GRADER.search(t):
            out("other grader")
            continue
        raw = not SLAB.search(t)
        if raw and (PLAYED_T.search(re.sub(r"\bHP\s?\d+|\d+\s?HP\b", "", t)) or es.PLAYED.search(t)):
            out("title says played")
            continue
        bid, sh = it.get("currentBidPrice") or it.get("price") or {}, (it.get("shippingOptions") or [{}])[0].get("shippingCost") or {}
        now_at, post = num(bid.get("value")), sh.get("value")
        is_, tt = "", t
        if raw and not HAS_NUM.search(t) and lib and time.time() - t0 < 420:
            im = pc.fetch(re.sub(r"/s-l\d+\.", "/s-l1600.", (it.get("image") or {}).get("imageUrl") or ""))
            g = lib.name(im) if im is not None else None
            told = {w for w in re.findall(r"[a-z]{3,}", pc.plain(t)) if w in C.by_word}
            if g and (told and told & set(g["words"]) and g["n"] >= 20 or not told and g["n"] >= 60 and g["n"] >= 2.5 * max(g["next"], 10)):
                v = pc.check(im, t, C, "JP" if JPT.search(t) else "EN", g["word"], [])
                if v and v["sure"]:
                    near = [v["shown"]] + [p for p, _, m in v["twins"] if abs(m) < 0.15 and p != v["shown"]]
                    s = C.c[min(near, key=lambda p: C.c[p]["lo"])]           # the least flattering version it could be
                    is_ = f"{s['name']} {s['num']} ({s['set']})"[:90]
                    tt = f"Pokemon {s['name']} {s['num']} {s['set']}" + (" Japanese" if s["lang"] == "JP" else "")
                    named += 1
        try:
            val = with_tcg(V.find(tt, raw), tt, raw, T)
        except Exception:
            val = None
        if not val:
            out("no value on file")
            continue
        c, g, v = val
        gv, thin = c["g"], c.get("thin") or []
        if SIDE.search(c["label"]):
            out("only a side printing's price on file")
            continue
        if odd_value(gv, base_g(g)) or (c["label"], g) in sus or v < 30 or wrong_print({"t": tt, "lab": c["label"], "v": v, "g": g, "photo": None, "pl": v}):
            out("cheap card or doubtful value")
            continue
        f = AU_RESALE * (THIN if base_g(g) in thin else 1)
        if not c.get("checked"):
            f *= 0.5 if JPT.search(tt) or re.search("reverse", c["label"], re.I) else 0.8
        fair = v * f
        p7, p8 = gv.get("PSA 7"), gv.get("PSA 8")
        at = lambda p, k: p * SELL_KEEP * (THIN if k in thin else 1) - GRADE_COST if p else None
        a7, a8 = at(p7, "PSA 7"), at(p8, "PSA 8")
        cap = 0.7 * fair
        if raw and a7:
            cap = max(cap, min(a7, fair))
        ship = num(post) if post not in (None, "") else 10
        cap = int((cap - ship) // 5 * 5)
        soon = (it.get("itemEndDate") or "") <= end
        under = soon and not (cap < 15 or now_at > 0.8 * cap or cap - now_at < 10)
        nobid = not it.get("bidCount") and now_at + ship <= NB_AT * fair and fair >= 25
        if not under and not nobid:
            out("bid already near its limit" if soon else "has bids or opens too high")
            continue
        twin = raw and any(CLASSIC.get(f"{int(a)}/{int(b)}", "\0") in tt.lower() for a, b in re.findall(r"\b(\d{1,3})\s*/\s*(\d{2,3})\b", tt))
        rows.append({"under": under, "nobid": nobid, "open": round(now_at + ship), "twin": 1 if twin else 0, "img": it.get("image", {}).get("imageUrl"), "id": i, "t": t[:120], "u": f"https://www.ebay.com.au/itm/{i}", "cc": "AU", "s": (it.get("seller") or {}).get("username"), "fb": (it.get("seller") or {}).get("feedbackPercentage"),
                     "g": g, "v": v, "lab": re.sub(r"\s+", " ", c["label"])[:80], "fair": round(fair), "bid": now_at, "bids": it.get("bidCount") or 0, "ends": it.get("itemEndDate"),
                     "post": post, "cap": cap, "a7": round(a7 - now_at - ship) if raw and a7 else None, "a8": round(a8 - now_at - ship) if raw and a8 else None, "is": is_,
                     "tcg": 0 if c.get("checked") else 1, "thin": 1 if base_g(g) in thin else 0, "day": c.get("checked") or "", "sw": search_words(c), "raw": raw, "feed": 1 if es.keep(t) else 0})
    rows.sort(key=lambda r: -(r["cap"] - r["bid"]))
    rows = [r for r in rows if r["under"]][:CHECKS] + sorted((r for r in rows if not r["under"]), key=lambda r: -(r["fair"] - r["open"]))[:NB_CHECKS]
    rows = rows[:max(20, can - calls)]           # on a short allowance the auctions under their limit are read first
    keep, wrong = [], []
    for r in rows:
        cond, wat = "", None
        try:
            it = es.get_item(tok, r["id"])
            calls += 1
            asp = es.aspects(it)
            cond = asp.get("card condition") or next((b for a, b in asp.items() if "condition" in a), "")
            if r["nobid"] and it.get("bidCount"):
                r["nobid"], r["bids"] = False, it["bidCount"]
                if not r["under"]:
                    out("has a bid now")
                    continue
            if r["raw"] and (PLAYED_CC.search(cond) and not RAW_OK.search(cond) or (DAMAGE if RAW_OK.search(cond) else es.PLAYED).search(es.page_text(it))):
                out("page says played")
                continue
            if es.REPRINT_SET.search(asp.get("set", "")) and not es.REPRINT_SET.search(r["t"]):
                out("page says reprint set")
                continue
        except Exception:
            pass
        pro, con = [], []
        if r["raw"] and pc and C and not r["is"]:
            seen = look(pc, C, r, it)
            if seen[0] == "no":
                out("photo shows another card: " + seen[1][:40])
                wrong.append({"t": r["t"], "u": r["u"], "why": "photo shows " + seen[1], "bid": r["bid"]})
                continue
            (pro if seen[0] == "yes" else con).append("photo matches the card in the title" if seen[0] == "yes" else "photo check couldn't confirm the card")
        if r["raw"] and RAW_OK.search(cond):
            pro.append("eBay condition field says Near Mint")
        elif r["raw"]:
            con.append("no condition given: check the photos closely")
        if r["a7"] is not None:
            pro.append(f"graded from today's bid, after costs: PSA 7 {'+' if r['a7'] >= 0 else '−'}A${abs(r['a7']):,}, PSA 8 {'+' if (r['a8'] or 0) >= 0 else '−'}A${abs(r['a8'] or 0):,}")
        if not r["feed"]:
            pro.append("the title gives no grade or Near Mint, so narrower searches miss it")
        if r["twin"]:
            con.append("an anniversary reprint shares this number: look for a 25 or 30 stamp beside the picture")
        if r["is"]:
            con.append(f"named from its photo as {r['is']}: check the number on the card")
        if r["tcg"]:
            con.append("value is TCGplayer's alone and can run high: check sold copies")
        if r["thin"]:
            con.append("value rests on few sales")
        if num(r["fb"], 100) < 98:
            con.append("seller has no feedback yet" if num(r["fb"]) == 0 else f"seller feedback {r['fb']}%")
        if r["post"] in (None, ""):
            con.append("postage not shown")
        n = len([k for k in con if not k.startswith("postage")])
        r.pop("img", None)
        r.update(pro=pro, con=con, look=advice(r["t"], r["g"]), tier=1 if not n else 2 if n == 1 else 3, pl=r["cap"], gap=r["fair"] - r["open"], resale=0, age=None)
        keep.append(r)
    keep.sort(key=lambda r: r["ends"])
    nob = [r for r in keep if r["nobid"]]
    if not far:                 # the days beyond four are only read every 11 hours: carry those over until then
        have = {r["id"] for r in nob}
        nob += [r for r in old.get("nobid", []) if r["id"] not in have and r["ends"] > end]
    nob.sort(key=lambda r: -r["gap"] / max(r["fair"], 1))
    keep = [r for r in keep if r["under"]]
    save("auctions.json", {"far_at": now.strftime(Z) if far else old.get("far_at", ""), "nobid": nob[:60], "at": now.strftime(Z), "looked": len(items), "why": why, "named": named, "items": keep, "wrong": wrong})
    print(f"auctions: {len(items)} looked at, {named} named from photos, {len(rows)} under their limit, {len(keep)} kept, {len(nob)} with no bids; {calls} calls; {why}")


if __name__ == "__main__":
    main()
