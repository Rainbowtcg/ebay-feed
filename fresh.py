"""Just listed: watches brand-new eBay listings between the daily scans, for the "Just listed" tab of best.html.

The daily scan sees a listing up to 24 hours after it goes up, and asks for a grade or Near Mint in the title. This looks at
the newest listings every half hour (fresh.yml) with a handful of calls, and at the newest Australian ones every 5 minutes (--quick):
  - every new Pokemon single in Australia, whatever its title says, plus ones that never say "Pokemon" or misspell it
  - new graded and Near Mint copies from the hunted years in Japan
Each is valued like the rest of the feed. One priced well under the fair price (see bestbuys.py) has its eBay page read,
and is kept only if the condition field doesn't say played. New Australian listings from the hunted eras with no card number
in the title can't be valued, so they go in a "look at the photo" list.
Every find is looked at again after 1, 3, 6, 12, 24, 48 and 96 hours to learn how long good prices really last (fresh_log.json).
Read only: it never bids, buys or contacts anyone. Uses at most FRESH_DAILY eBay calls a day.
"""
import json
import os
import re
import statistics
import subprocess
import sys
import time
import urllib.error
from datetime import datetime, timedelta, timezone

import ebay_search as es
import quota
from bestbuys import (JPT, MIN_VALUE, PLAYED_CC, RAW_OK, STALE, STALE_DAYS, THIN, advice, load, num, odd_value, save, wrong_print)
from enrich import AU_RESALE, MODERN, PLAYED_T, SELL_KEEP, SLAB, REV, SV_MEP, TCG_ONLY, TcgPrices, Values, base_g, search_words, with_tcg
from feedlib import land_aud, landed_aud

FRESH_DAILY = int(os.environ.get("FRESH_DAILY", "1500"))
PAGES_AU = 4                     # up to 800 newest Australian singles a run; stops at listings already looked at
UNDER = 0.80                     # a find costs 80% or less of the fair price ...
PHOTO_SECS = int(os.environ.get("PHOTO_SECS", "300"))                 # time for naming cards from photos in one look
MIN_SAVE = 20                    # ... and at least A$20 less
CHECK_AT = [1, 3, 6, 12, 24, 48, 96]
# eBay refuses searches over 100 characters, so names and years are split over several lines
SEARCHES = [("pokemon", "AU", PAGES_AU),
            ("(charizard,blastoise,venusaur,pikachu,mewtwo,mew,lugia,umbreon) -pokemon -pokémon", "AU", 1),
            ("(espeon,gengar,rayquaza,dragonite,gyarados,eevee,celebi,tyranitar) -pokemon -pokémon", "AU", 1),
            ("(pokeman,pokmon,pokemom,pokimon,pokémom,\"pocket monsters\")", "AU", 1),
            ("pokemon psa (1996,1997,1998,1999,2000,2001,2002,2003,2004,2005,2006)", "JP", 1),
            ("pokemon psa (2007,2008,2009,2010,2011,2012,2013,2014,2015,2016)", "JP", 1),
            ("pokemon japanese \"near mint\" (1996,1997,1998,1999,2000,2001,2002,2003)", "JP", 1),
            ("pokemon japanese promo psa", "JP", 1), ("pokemon japanese \"old back\"", "JP", 1)]
REPLAY = [("pokemon", "AU", 10), ("pokemon holo", "AU", 6), ("pokemon rare", "AU", 5), ("pokemon wotc", "AU", 3), ("old pokemon card", "AU", 3), ("vintage pokemon", "AU", 3),
          ("pokemon (charizard,blastoise,venusaur,pikachu,mewtwo,mew,lugia)", "AU", 4), ("pokemon ex holo", "AU", 3), SEARCHES[1], SEARCHES[2], SEARCHES[3]]
DAMAGE = re.compile(r"\bcreas|\bdent(s|ed)?\b|\bbent\b|\btorn\b|\btear\b|water damage|(moderately|heavily|lightly) played|\bpoor\b", re.I)
HAS_NUM = re.compile(r"\d+\s*/\s*[\da-z-]+|#\s?\d+|\bno\.?\s?\d+|\b(xy|bw|sm|swsh|dp|hgss)\s?\d{2,3}\b", re.I)
Z = "%Y-%m-%dT%H:%M:%SZ"


def ts(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        return None


def by_photo(rows, V, T, es, tok, call, left, finds, vague, out):
    """Names each card from its photo and prices the least flattering version it could be. Adds to finds or the photo list."""
    try:
        import photocheck as pc
        import photoname as pn
        C = pc.Cards()
        lib = pn.Lib(C)
    except Exception as e:
        print("fresh: photo naming not available:", str(e)[:120], file=sys.stderr)
        C = lib = None
    t0, named = time.time(), 0
    for b, x in rows:
        t = b["t"]
        g = v = None
        if lib and time.time() - t0 < PHOTO_SECS:
            im = pc.fetch(f"https://i.ebayimg.com/images/g/{b['img']}/s-l1600.jpg")
            g = lib.name(im) if im is not None else None
            told = {w for w in re.findall(r"[a-z]{3,}", pc.plain(t)) if w in C.by_word}
            if g and told:
                if not told & set(g["words"]):
                    g = None             # the title names another Pokemon: don't trust the photo guess
                elif not g["sure"] and g["n"] < 20:
                    g = None
            elif g and not (g["n"] >= 60 and g["n"] >= 2.5 * max(g["next"], 10)):
                g = None                 # nothing in the title backs it up, so it has to be clear-cut
            if g:
                v = pc.check(im, t, C, "JP" if JPT.search(t) else "EN", g["word"], [])
        if not v:
            if es.PAWN_ERA.search(t):
                page_ok(b, es, tok, call, left) and vague.append(b)
            else:
                out("no number, photo not recognised")
            continue
        named += 1
        s = C.c[v["shown"]]
        near = [v["shown"]] + [p for p, _, m in v["twins"] if abs(m) < 0.15 and p != v["shown"]]
        low, mark = C.cheapest(near, t)
        if mark:
            s = C.c[low]                 # priced as the plain card; the photo list still shows what the stamped one is worth
        lo, hi = min(C.c[p]["lo"] for p in near + [low]), max(C.c[p]["hi"] for p in near)
        b["is"] = f"{s['name']} {s['num']} ({s['set']})"[:90]
        jp = bool(JPT.search(t)) or s["lang"] == "JP"
        b["lo"], b["hi"] = lo, hi
        val = None
        try:
            val = with_tcg(V.find(f"Pokemon {s['name']} {s['num']} {s['set']} near mint" + (" Japanese" if jp else ""), True), "", False, T)
        except Exception:
            pass
        worth = min(lo, val[2]) if val and val[1] == "Raw" else lo
        fair = worth * AU_RESALE * TCG_ONLY
        if v["sure"] and worth >= MIN_VALUE and b["pl"] <= UNDER * fair and fair - b["pl"] >= MIN_SAVE:
            cond = page_ok(b, es, tok, call, left)
            if not cond:
                out("page says played")
                continue
            con = ["named from its photo: check the number at the bottom of the card, and that it isn't a reprint"]
            if not b.get("nm"):
                con.append("no condition given: check the photos closely")
            if num(x["feedback"], 100) < 98:
                con.append("seller has no feedback yet" if num(x["feedback"]) == 0 else f"seller feedback {x['feedback']}%")
            n = len(con)
            if mark:
                con.append(f"priced as the plain card: worth more (about A${hi:,}) if it has the {mark.title()} mark")
            finds.append(dict(b, g="Raw", v=round(worth), lab=b["is"], fair=round(fair), gap=round(fair - b["pl"]), sw=f"{s['name']} {s['num']}", con=con,
                              pro=["the title doesn't say which card it is, so other buyers may miss it"], look=advice(t + " " + s["num"], "Raw"),
                              resale=round(worth * SELL_KEEP - b["pl"]), tier=2 if n == 1 else 3, feed=0, photo=1,
                              words=1 if re.search("pok[eé]mon", t, re.I) else 0))
        elif hi >= 25 and b["pl"] <= hi:
            page_ok(b, es, tok, call, left) and vague.append(b)
        else:
            out("named from photo, not under its price")
    print(f"fresh: {len(rows)} titles without a number, {named} named from the photo, {time.time() - t0:.0f}s")
    return named


def live_copy(es, tok, call, left, lab, t, raw, g, me, cc):
    """The cheapest other live copy a buyer here could really choose: same card and number, same finish, same grade (or, when raw,
    a condition field that says Near Mint), in the same country as the find and never from the US, UK or Canada.
    (price delivered, link, how many titles matched) - price None when nothing qualifies; None when it couldn't look."""
    n = re.search(r"\b([a-z]{0,3}\d+)\s*/\s*([a-z]{0,3}\d+)\b", t, re.I)
    name = re.sub(r"[^a-z' ]", " ", re.split(r"[(\[#]|\d", lab)[0].lower()).strip()
    if not n or not name or left[0] <= 12 or cc in ("US", "GB", "CA"):
        return None
    a, b = n[1], n[2]
    nums = list(dict.fromkeys([f"{a}/{b}"] + ([f"{int(a)}/{int(b)}", f"{a.zfill(3)}/{b.zfill(3)}"] if a.isdigit() and b.isdigit() else [])))
    same = re.compile(r"(?<![\da-z])0*%s\s*/\s*0*%s(?!\d)" % (re.escape(a.lstrip("0") or a), re.escape(b.lstrip("0") or b)), re.I)
    try:
        its = call(es.search, tok, f"{name} ({','.join(nums)})"[:100], cc, limit=50).get("itemSummaries") or []
    except Exception:
        return None
    rows, rev, first = [], bool(REV.search(t) or "reverse" in lab.lower()), bool(re.search(r"\b1st\b|first ed", t, re.I))
    for it in its:
        i = it.get("legacyItemId") or ((it.get("itemId") or "").split("|") + ["", ""])[1]
        x = it.get("title") or ""
        if (i == me or not same.search(x) or "FIXED_PRICE" not in (it.get("buyingOptions") or []) or it.get("itemGroupHref") or es.reprint_hit(x) or es.JUNK.search(x)
                or (it.get("itemLocation") or {}).get("country") != cc or bool(REV.search(x)) != rev or bool(re.search(r"\b1st\b|first ed", x, re.I)) != first):
            continue
        if raw and (SLAB.search(x) or es.PLAYED.search(x)) or not raw and not re.search(r"\b" + re.escape(g).replace(r"\ ", r"\s*") + r"\b(?!\.)", x, re.I):
            continue
        pr, sh = it.get("price") or {}, (it.get("shippingOptions") or [{}])[0].get("shippingCost") or {}
        y = {"price": pr.get("value"), "currency": pr.get("currency"), "post": sh.get("value"), "postCurrency": sh.get("currency"), "options": it.get("buyingOptions"), "country": cc}
        p = land_aud(y)
        if p:
            rows.append((landed_aud(y, p), i))
    rows.sort()
    for pl, i in rows[:4]:                      # a raw copy only counts when its own page says Near Mint
        if raw:
            b2 = {"id": i}
            if left[0] <= 5 or not page_ok(b2, es, tok, call, [99]) or not b2.get("nm"):
                continue
        return round(pl), f"https://www.ebay.com.au/itm/{i}", len(rows)
    return None, None, len(rows)


def unpriced(es, tok, call, left, t, pl, x, asks, base, raw):
    """A new listing with no sold price, well under at least two other sellers' live copies of the same card (noprice.py): a lead to
    check, not a find. The other copies come from the last full scan, so the cheapest is opened to make sure it's still for sale."""
    import noprice
    from feedlib import grade_of
    if pl < noprice.MIN_PRICE or x["country"] not in noprice.HOME or left[0] <= 12:
        return None
    try:
        k = noprice.key(t, grade_of(t) or ("Raw" if raw else ""))
        if not k or k not in asks:
            return None
        o, code = [a for a in asks[k] if a[2] != base["id"]], noprice.set_of(t) or ""
        hit = noprice.judge(pl, x["seller"] or "", o, code)
        b = dict(base)
        if not hit or not page_ok(b, es, tok, call, left) or raw and not b.get("nm"):
            return None
        while hit:                               # drop copies that have sold since the scan, and compare again
            try:
                q = call(es.get_item, tok, hit[0][2])
                if "OUT_OF_STOCK" not in [a.get("estimatedAvailabilityStatus") for a in q.get("estimatedAvailabilities") or []]:
                    break
            except Exception:
                pass
            if left[0] <= 5:
                return None
            o = [a for a in o if a[2] != hit[0][2]]
            hit = noprice.judge(pl, x["seller"] or "", o, code)
        return noprice.entry(t, pl, hit, **{k2: v for k2, v in b.items() if k2 not in ("t", "pl")}, g=k.rsplit("|", 1)[-1]) if hit else None
    except Exception as e:
        print("fresh: no-price comparison failed:", str(e)[:120], file=sys.stderr)
        return None


def page_ok(b, es, tok, call, left):
    """Reads the listing's condition field. False when it says played."""
    if left[0] <= 40:
        return True
    try:
        asp = es.aspects(call(es.get_item, tok, b["id"]))
    except Exception:
        return True
    cond = asp.get("card condition") or next((v for k, v in asp.items() if "condition" in k), "")
    b["nm"] = 1 if RAW_OK.search(cond) else 0
    return not (PLAYED_CC.search(cond) and not RAW_OK.search(cond))


def main():
    now = datetime.now(timezone.utc)
    st = load("fresh_log.json", {"seen": {}, "log": {}, "days": {}, "runs": []})
    quota_day = (now - timedelta(hours=8)).date().isoformat()          # eBay's daily count restarts at midnight Pacific
    used = st["days"].get(quota_day, 0)
    if used >= FRESH_DAILY:
        print(f"fresh: {used} calls used today, resting")
        return
    left = [FRESH_DAILY - used]
    tok = es.token(os.environ["EBAY_CLIENT_ID"], os.environ["EBAY_CLIENT_SECRET"])
    if quota.spare(tok, "just listed", 40) < 40:
        print("fresh: saving eBay calls for the morning feed, resting")
        return

    def call(f, *a, **k):
        left[0] -= 1
        time.sleep(0.15)
        return f(*a, **k)

    # 0. sellers being watched: every new card of theirs (sellerwatch.py)
    if "--replay" not in sys.argv and os.environ.get("ALERT_ISSUE") == "1":
        try:
            import sellerwatch
            before = dict(st.get("watch") or {})
            w = sellerwatch.run(es, tok, call, st, load("tcg.json", {}).get("cards") or [])
            if w and not sellerwatch.alert(w):
                st["watch"] = before             # not sent: try again next look
            elif w:
                open(".found", "w").close()
            print(f"seller watch: {len(st.get('watch') or {})} listings known, {len(w)} new")
        except Exception as e:
            print("::warning::seller watch failed:", str(e)[:200])
        if "--quick" not in sys.argv:            # cards being watched, whatever their year (cardwatch.py): 2 calls a full look
            try:
                import cardwatch
                before = dict(st.get("cards") or {})
                w = cardwatch.run(es, tok, call, st)
                if w and not cardwatch.alert(w):
                    st["cards"] = before
                print(f"card watch: {len(st.get('cards') or {})} listings known, {len(w)} new")
            except Exception as e:
                print("::warning::card watch failed:", str(e)[:200])

    # 1. newest listings
    first_run = not st["seen"]
    # "--replay": a field test over live Australian listings already seen; writes photoname_replay.json and nothing else
    replay = "--replay" in sys.argv
    if replay:
        st["seen"] = {"x": "0"}
        left[0] = 400
    quick = "--quick" in sys.argv          # between the full looks: only the newest Australian singles, 1-2 calls
    new, looked = [], 0
    for q, c, pages in (REPLAY if replay else SEARCHES[:1] if quick else SEARCHES):
        for pg in range(pages):
            if left[0] <= 5:
                break
            try:
                res = call(es.search, tok, q, c, offset=200 * pg, sort="newlyListed")
            except Exception as e:
                print("fresh: search failed", q[:40], c, e, file=sys.stderr)
                break
            its = res.get("itemSummaries") or []
            fresh = 0
            for it in its:
                i = it.get("legacyItemId") or ((it.get("itemId") or "").split("|") + ["", ""])[1]
                if not i or i in st["seen"]:
                    continue
                st["seen"][i] = now.strftime("%m%d")
                fresh += 1
                new.append((i, it, c, q))
            looked += len(its)
            if fresh < 0.25 * max(1, len(its)) and not replay:
                break
    V = Values(load("values.json", {"cards": []})["cards"])
    T = TcgPrices(load("tcg.json", {}))
    PB = load("prices.json", {"cards": []})
    book, asks, leads = {(r[0], r[1]): (r[5] or [0])[0] for r in PB["cards"]}, PB.get("asks") or {}, []
    sus = {(c.get("label"), c.get("grade")) for c in load("values_suspect.json", {}).get("cards", [])}
    today = now.date()
    finds, vague, valued, ages, why, nameless = [], [], 0, [], {}, []

    def out(k):
        why[k] = why.get(k, 0) + 1
    for i, it, c, q in new:
        t = it.get("title") or ""
        made = ts(it.get("itemCreationDate"))
        if made and made > now - timedelta(days=2):
            ages.append((now - made).total_seconds() / 3600)
        if es.reprint_hit(t) or es.JUNK.search(t):
            out("reprint, lot or pick-your-own")
            continue
        if MODERN.search(t) or SV_MEP.search(t):
            out("modern")
            continue
        opts = it.get("buyingOptions") or []
        pr, sh = it.get("price") or {}, (it.get("shippingOptions") or [{}])[0].get("shippingCost") or {}
        x = {"id": i, "title": t, "price": pr.get("value"), "currency": pr.get("currency"), "post": sh.get("value"), "postCurrency": sh.get("currency"),
             "options": opts, "country": (it.get("itemLocation") or {}).get("country"), "seller": (it.get("seller") or {}).get("username"),
             "feedback": (it.get("seller") or {}).get("feedbackPercentage")}
        if "FIXED_PRICE" not in opts or it.get("itemGroupHref") or it.get("itemGroupType"):
            out("auction or several options")
            continue
        p = land_aud(x)
        if not p:
            continue
        pl = landed_aud(x, p)
        base = {"id": i, "t": t[:120], "u": f"https://www.ebay.com.au/itm/{i}", "pl": round(pl), "cc": x["country"], "s": x["seller"], "fb": x["feedback"],
                "bo": 1 if "BEST_OFFER" in opts else 0, "made": (made or now).strftime(Z), "seen": now.strftime(Z)}
        played = PLAYED_T.search(re.sub(r"\bHP\s?\d+|\d+\s?HP\b", "", t)) or es.PLAYED.search(t)
        raw = not SLAB.search(t)
        try:
            val = with_tcg(V.find(t, raw), t, raw, T)
        except Exception:
            val = None
        if not val:
            img = (re.search(r"/images/g/([^/]+)/", (it.get("image") or {}).get("imageUrl") or "") or [0, ""])[1]
            if (c == "AU" and raw and not played and not HAS_NUM.search(t) and 5 <= pl <= 400 and not first_run and img
                    and not re.search(r"\bm\d\b|\bme:|mega evolution|\(rr\)|double rare|storm emeralda|\b(vstar|vmax|sir|sar)\b", t, re.I)
                    and not re.search(r"\b(proxy|custom|gold metal|sticker|energy|orica|choose|pick|select|digimon|yu-?gi-?oh|magic|one piece|lorcana)\b", t, re.I)):
                nameless.append((dict(base, img=img), x))
            else:
                hit = None if played and raw else unpriced(es, tok, call, left, t, pl, x, asks, base, raw)
                if hit:
                    leads.append(hit)
                    out("no value on file, but well under other copies")
                else:
                    out("no value on file")
            continue
        valued += 1
        card, g, v = val
        lab = re.sub(r"\s+", " ", card["label"])[:80]
        thin = base_g(g) in (card.get("thin") or [])
        tcg_only = not card.get("checked")
        try:
            vage = (today - datetime.fromisoformat(card["checked"]).date()).days
        except Exception:
            vage = 0
        f = AU_RESALE * (THIN if thin else 1) * (STALE if vage > STALE_DAYS else 1)
        if tcg_only:
            f *= TCG_ONLY
        nxt = book.get((lab, g))
        fair = min(v * f, nxt) if nxt else v * f
        r = {"t": t, "lab": lab, "v": v, "g": g, "photo": None, "pl": pl}
        if (played and raw) or v < MIN_VALUE or pl < 0.3 * v or odd_value(card["g"], base_g(g)) or (card["label"], g) in sus or wrong_print(r):
            out("played, cheap card or doubtful value")
            continue
        if pl > UNDER * fair or fair - pl < MIN_SAVE or left[0] <= 3:
            out("not under fair")
            continue
        # the listing's own page: condition, and whether it's already gone
        try:
            page = call(es.get_item, tok, i)
        except Exception:
            continue
        asp = es.aspects(page)
        cond = asp.get("card condition") or next((b for a, b in asp.items() if "condition" in a), "")
        if raw and (PLAYED_CC.search(cond) and not RAW_OK.search(cond) or (DAMAGE if RAW_OK.search(cond) else es.PLAYED).search(es.page_text(page))):
            out("page says played")
            continue
        if es.REPRINT_SET.search(asp.get("set", "")) and not es.REPRINT_SET.search(t):
            continue
        pro, con = [], []
        live = live_copy(es, tok, call, left, lab, t, raw, g, i, x["country"])
        if live and live[0]:                    # judge it against that copy too, not only the price guide
            nxt = min(nxt or live[0], live[0])
            fair = min(fair, nxt)
            if pl > UNDER * fair or fair - pl < MIN_SAVE:
                out("another copy as good costs about the same")
                continue
        if nxt and pl < nxt:
            pro.append(f"{round(100 * (1 - pl / nxt))}% under the cheapest other copy (A${nxt:,})")
        if raw and RAW_OK.search(cond):
            pro.append("eBay condition field says Near Mint")
        elif raw:
            con.append("no condition given: check the photos closely")
        if not nxt:
            con.append(("no other Near Mint copy" if raw else "no other copy in this grade") + " for sale in that country to compare with" if live else "no other live copy to compare with")
        if thin:
            con.append("value rests on few sales")
        if tcg_only:
            con.append("value is TCGplayer's alone and can run high: check sold copies")
        if card.get("split"):
            con.append(f"two price sources disagree by more than half (the other says A${card['split']:,}): check sold copies")
        if vage > STALE_DAYS:
            con.append(f"value last checked {vage} days ago: look at recent sales")
        if num(x["feedback"], 100) < 98:
            con.append("seller has no feedback yet" if num(x["feedback"]) == 0 else f"seller feedback {x['feedback']}%")
        if x["post"] in (None, ""):
            con.append("postage not shown")
        n = len([k for k in con if not k.startswith("postage")])
        finds.append(dict(base, **({"tcg": 1} if tcg_only else {}), g=g, v=v, lab=lab, fair=round(fair), gap=round(fair - pl), sw=search_words(card), pro=pro, con=con, look=advice(t, g),
                          resale=round(v * f / AU_RESALE * SELL_KEEP - pl), tier=1 if not n else 2 if n == 1 else 3,
                          feed=1 if es.keep(t) else 0, words=1 if re.search("pok[eé]mon", t, re.I) else 0))

    # 1b. titles with no card number: name the card from its photo (photoname.py) and price that
    named = by_photo(nameless, V, T, es, tok, call, left, finds, vague, out) if nameless else 0

    if replay:
        save("photoname_replay.json", {"at": now.strftime(Z), "new": len(new), "nameless": len(nameless), "named": named, "finds": finds, "vague": vague, "why": why})
        print(f"replay: {len(new)} listings, {len(nameless)} without a number, {named} named, {len(finds)} finds, {len(vague)} for the photo list; {why}")
        return

    # 2. how long did earlier finds last?
    for i, L in st["log"].items():
        if L.get("gone") or L["n"] >= len(CHECK_AT) or left[0] <= 2:
            continue
        if (now - ts(L["seen"])).total_seconds() / 3600 < CHECK_AT[L["n"]]:
            continue
        try:
            page = call(es.get_item, tok, i)
            av = [a.get("estimatedAvailabilityStatus") for a in page.get("estimatedAvailabilities") or []]
            gone = "OUT_OF_STOCK" in av
        except urllib.error.HTTPError as e:
            if e.code != 404:
                continue
            gone = True
        except Exception:
            continue
        while L["n"] < len(CHECK_AT) and (now - ts(L["seen"])).total_seconds() / 3600 >= CHECK_AT[L["n"]]:
            L["n"] += 1
        L["last"] = now.strftime(Z)
        if gone:
            L["gone"] = round((now - ts(L["made"])).total_seconds() / 3600, 1)
    for f in finds:
        st["log"].setdefault(f["id"], {"t": f["t"][:80], "made": f["made"], "seen": f["seen"], "pl": f["pl"], "fair": f["fair"], "cc": f["cc"], "tier": f["tier"],
                                       "feed": f["feed"], "words": f["words"], "n": 0})

    # 3. save: finds from the last 3 days, vague ones from the last 2
    old = load("fresh.json", {"finds": [], "vague": []})
    def still(f):                                # finds kept from earlier looks are judged by today's markdown, not the one they were found with
        if f.get("gone") or f.get("photo") or not any("TCGplayer's alone" in c for c in f.get("con") or []):
            return True
        f["fair"] = min(f["fair"], round(f["v"] * AU_RESALE * TCG_ONLY))
        f["gap"], f["tcg"] = f["fair"] - f["pl"], 1
        return f["pl"] <= UNDER * f["fair"] and f["gap"] >= MIN_SAVE
    old["finds"] = [f for f in old["finds"] if still(f)]
    have = {f["id"] for f in finds}
    keep = [f for f in old["finds"] if f["id"] not in have and ts(f["seen"]) > now - timedelta(days=3)]
    allf = sorted(finds + keep, key=lambda f: f["seen"], reverse=True)
    for f in allf:
        f["gone"] = st["log"].get(f["id"], {}).get("gone")
    vg = (sorted(vague, key=lambda f: f["pl"]) + [f for f in old["vague"] if ts(f["seen"]) > now - timedelta(days=2)])[:80]
    calls = FRESH_DAILY - used - left[0]
    st["days"] = {k: v for k, v in {**st["days"], quota_day: used + calls}.items() if k >= (now - timedelta(days=10)).date().isoformat()}
    ok = {(now - timedelta(days=d)).strftime("%m%d") for d in range(8)}
    st["seen"] = {k: v for k, v in st["seen"].items() if v in ok}
    st["log"] = {k: v for k, v in st["log"].items() if ts(v["seen"]) > now - timedelta(days=45)}
    med = round(statistics.median(ages), 1) if ages else None
    st["runs"] = (st["runs"] + [{"at": now.strftime(Z), "new": len(new), "valued": valued, "finds": len(finds), "named": named, "calls": calls, "age": med}])[-400:]
    done = [L for L in st["log"].values() if L.get("gone") or L["n"] >= 5]
    stats = {"followed": len(done), "gone24": sum(1 for L in done if L.get("gone") and L["gone"] <= 24), "runs24": sum(ts(r["at"]) > now - timedelta(days=1) for r in st["runs"]),
             "new24": sum(r["new"] for r in st["runs"] if ts(r["at"]) > now - timedelta(days=1))}
    save("fresh_log.json", st)
    ld = (sorted(leads, key=lambda f: f["pl"] / f["next"]) + [f for f in old.get("leads") or [] if ts(f["seen"]) > now - timedelta(days=2) and f["id"] not in {q["id"] for q in leads}])[:40]
    save("fresh.json", {"at": now.strftime(Z), "finds": allf[:60], "leads": ld, "vague": vg, "stats": stats})
    print(f"fresh: {looked} looked at, {len(new)} new, {valued} valued, {len(finds)} finds, {len(vague)} vague; median age {med}h; {calls} calls ({used + calls} today); left out: {why}")

    # 4. phone alert, best-supported first; anything with more than one doubt says so
    if finds:
        open(".found", "w").close()          # tells fresh.yml to publish straight away
    top = sorted([f for f in finds if f["gap"] >= (20 if f["tier"] <= 2 else 30) and f["pl"] <= 1500], key=lambda f: (f["tier"], -f["gap"]))
    if top and os.environ.get("ALERT_ISSUE") == "1" and not first_run:
        who = os.environ.get("ALERT_MENTION", "Rainbowtcg")
        body = f"@{who} Just listed, well under the fair price. Check the photos and sold prices first.\n\n" + "\n".join(
            f"- {'' if f['tier'] <= 2 else 'CHECK THE VALUE FIRST: '}**A${f['pl']:,}** delivered, A${f['gap']:,} under a A${f['fair']:,} fair price: {f['t']} ({f['g']}, {f['cc']}, {f['s']})  \n"
            f"  careful: {'; '.join(f['con']) or 'nothing found'}  \n  {f['u']}" for f in top[:8])
        r = subprocess.run(["gh", "issue", "create", "--title", (f"A${top[0]['pl']:,} (fair A${top[0]['fair']:,}): {top[0]['t'][:70]}" + (f" +{len(top) - 1} more" if len(top) > 1 else "")), "--body", body], capture_output=True, text=True, timeout=120)
        print(r.stdout.strip() or r.stderr.strip())


if __name__ == "__main__":
    main()
