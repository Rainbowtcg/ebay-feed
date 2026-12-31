"""Best buys: one ranked, evidence-checked list from everything the feed knows, for best.html.

Runs after enrich.py. Reads listings.json, stores.json, enrich.json, history.json, values.json, values_suspect.json,
photocheck.json, artists.json. Writes best.json (the page), prices.json (price book), best.md (summary) and
best_check.json (what each finalist's eBay page said, kept 30 days; enrich.py and build_feed.py hide the played ones).

A price only counts as good when it beats BOTH the cautious sold value (90% of the US-converted value, less again when it
rests on few sales) AND the next-cheapest live copy from another seller. Asking prices are never used as a value.
Finalists get one eBay call each (BEST_CHECKS, needs EBAY_CLIENT_ID/SECRET): sold or ended ones go, and copies whose
Card Condition says played are dropped even when the title says Near Mint.

Lessons built in (27 Dec 2026): listings well under value usually go within a week, so one that has sat for two weeks gets a
warning; a value resting on few sales is a warning; a raw price at or above the PSA 9 price is a bad value, not a bargain.
"""
import json
import os
import re
import sys
import urllib.error
from datetime import date, datetime, timedelta, timezone

from enrich import (AU_RESALE, CLASSIC, GRADE_COST, MODERN, PLAYED_T, SELL_KEEP, SKIP_CC, SLAB, SV_MEP, TCG_ONLY, base_g, corrections,
                    seller_type, stock_photos)
from feedlib import land_aud, landed_aud, unproven

HERE = os.path.dirname(os.path.abspath(__file__))
BEST_CHECKS = int(os.environ.get("BEST_CHECKS", "150"))   # eBay calls per run
RECHECK_H = 20                    # a page read within this many hours isn't read again
STALE_DAYS, STALE = 21, 0.85     # values up to 2 weeks old barely move (measured Dec 2026); older ones are marked down
THIN = 0.80                       # few sales: count 80% of the value
OLD_DAYS = 14                     # still unsold after this long: probably a reason
MIN_GAP, MIN_VALUE = 20, 40       # A$ under the fair price / card value before a listing is worth ranking
OFFER_AT = 0.85                   # aim to pay this share of the fair price
OFFER_LOW = 0.65                  # offers under 65% of the asking price are rarely taken (accepted ones seen: 66% and 80%)
AUC_HOURS, AUC_CAP = 84, 0.70     # auctions ending within 3.5 days; most to pay = 70% of the cautious value
SIT_DAYS, SIT_LOW = 60, 0.55      # "sitting" tab: listed this long, and the most worth paying is at least this share of the asking price
BUDGET = 1000                     # A$: the finder hides dearer slabs by default, so does this page
JPT = re.compile(r"japan|\bjpn?\b|/[a-z]{1,4}-p\b", re.I)
RAW_OK = re.compile(r"near mint|\bmint\b", re.I)
PLAYED_CC = re.compile(r"played|poor|damaged|excellent(?!.*near mint)|very good", re.I)
JP_NO = re.compile(r"\bno\.?\s?\d{1,3}\b", re.I)

NICHE = [
    ("No symbol and no rarity", r"no[- ](set[- ])?symbol|no[- ]rarity",
     "Early print runs that left the set symbol (English Jungle) or rarity mark (first Japanese Base cards) off. Look at the spot below the picture, or the bottom right corner on Japanese cards."),
    ("Factory errors", r"\bmis-?print|\bmiscut|\berror\b|gr[ae]y stamp|ghost stamp|\bd edition|shifted|double print|square cut|\bcrimp",
     "Real errors happen at the factory. Named, well-known errors resell; one-off ink marks and slightly off-centre cards mostly don't. Ask for a close photo."),
    ("Early Japanese releases", r"carddass|topsun|\bvending\b|gift set|quick starter|intro(ductory)? pack|(squirtle|bulbasaur) deck",
     "Sold outside normal packs in 1995 to 1999, so many buyers never search for them. The same art can also be a cheaper pack card: check for a set symbol."),
    ("Consecutive slab numbers", r"sequential|consecutive",
     "Two or more slabs with certificate numbers in a row. Collectors of a pair pay a little extra, but only when the cards belong together. Check every number."),
    ("Yuka Morii clay cards", None,
     "Photographs of models she sculpts. Ungraded copies cost more than similar cards; graded ones barely do, so graded can be the better way in."),
    ("Tomokazu Komiya", r"komiya", "Loose, odd drawings with a loyal following. Ungraded copies run a little over similar cards; high grades have not."),
    ("Prerelease, staff and stamped", r"pre-?release|\bstaff\b|\bstamped\b|winner stamp|worlds? (20\d\d|championship)",
     "The stamp is the value, so it must be sharp and in the right place. Staff versions are scarcer than ordinary prerelease ones."),
    ("Holo swirls", r"\bswirl", "A swirl in the holo pattern. A nice extra when it costs nothing; most sellers now charge for it, so compare with a plain copy."),
]
WARN_REPRINT = re.compile(r"\b(4/102|149/147|106/105|15/132|9/95|88/92|94/102|101/108|2/102|15/102)\b")


def P(f):
    return os.path.join(HERE, f)


def load(f, d):
    try:
        return json.load(open(P(f), encoding="utf-8"))
    except Exception:
        return d


def save(f, o):
    tmp = P(f + ".tmp")
    json.dump(o, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, P(f))


def num(v, d=0.0):
    try:
        return float(v)
    except Exception:
        return d


def odd_value(g, grade):
    """The card's own prices contradict each other, so its value can't be trusted for this grade."""
    v = g.get(grade)
    order = ["Raw", "PSA 7", "PSA 8", "PSA 9", "PSA 10"]
    if not v or grade not in order:
        return False
    for hi in order[max(order.index(grade), 2) + (1 if grade != "Raw" else 0):]:   # raw is compared with PSA 8 and up
        if g.get(hi) and v > 0.95 * g[hi]:
            return True
    return False


MODERN_SUFFIX = r"[\s-]*(?:(?:&|and)\s\w+[\s-]*)?(gx|ex|v-?max|v-?star|v-?union|v)\b"
OLD_SET = re.compile(r"base set|jungle|fossil|rocket gang|gym |neo (genesis|discovery|revelation|destiny)|expedition|aquapolis|skyridge|town on no map|"
                     r"wind from the sea|split earth|mysterious mountains|reviving legends|carddass|vending", re.I)


def other_era(t, lab):
    """A modern GX/EX/V card, or a card dated 2012 or later in the title, priced as an old card that shares its number
    (Espeon GX 024 of 2016 was priced as the 2001 Reviving Legends Espeon 024)."""
    if re.search(r"-P\b|\b(xy|sm|sword|scarlet)[^#]*base set|celebrations|anniversary|classic", lab, re.I) or not (OLD_SET.search(lab) or re.search(r"\bNo\.\s*\d", lab)):
        return False
    m = re.match(r"(?:japanese |chinese |1st edition )*(.*?)\s*(?:\[|#|\(|\d+/|no\.|$)", lab, re.I)
    for w in {w for w in re.findall(r"[a-z\u00e9'.-]{3,}", (m.group(1) if m else lab).lower())} - {"set", "the", "neo", "base", "gym", "promo", "dark", "light", "mega"}:
        k = re.search(r"\b" + re.escape(w) + MODERN_SUFFIX, t, re.I)
        if k and not re.search(r"\b(gx|ex|v|v-?max|v-?star|v-?union)\b", lab, re.I) and not re.search(r"\bex[\s+/-]*(mint|nm|mt|vg)|condition ex", t, re.I):
            return True
    y = re.findall(r"\b(19[89]\d|20[0-2]\d)\b", t)
    return bool(y and min(map(int, y)) >= 2012 and OLD_SET.search(lab) and not re.search("celebrations|anniversary|classic", t, re.I))


def wrong_print(r):
    """The title points at a cheaper printing than the one it was priced as."""
    t, lab = r["t"], r["lab"]
    if other_era(t, lab):
        return True
    if WARN_REPRINT.search(t) and r["v"] >= 100 and r["photo"] != "match" and (
            r["g"] == "Raw" or re.search(r"\b202[1-6]\b", t)) and r["pl"] < 0.7 * r["v"]:
        return True              # numbers reused by the 25th and 30th anniversary sets
    if r["pl"] < 0.6 * r["v"] and any(CLASSIC.get(f"{int(p)}/{int(q)}", "\0") in t.lower() for p, q in re.findall(r"\b(\d{1,3})\s*/\s*(\d{2,3})\b", t)):
        return True              # any card with a Celebrations or 30th Celebration twin, at far under the original's price
    if re.search(r"premium file", t, re.I) and not re.search(r"premium file", lab, re.I):
        return True              # Neo Premium File promos share No. numbers with dearer set cards
    if JP_NO.search(t + " " + lab) and re.search(r"\bpromo\b", t, re.I) and re.search(r"neo (genesis|discovery|revelation|destiny)", lab, re.I):
        return True
    if re.search(r"#\s?0*(196|197|243|244|245|157|160|154)\b", t) and re.search(r"\bpromo\b", t, re.I) and not re.search("promo|premium", lab, re.I):
        return True
    if re.search(r"\bpromo\b.{0,12}\b(157|160|154|196|197|243|244|245)\b", t, re.I) and not re.search("promo|premium", lab, re.I):
        return True
    return False


def advice(t, grade):
    """The one or two things to look at before paying for this kind of card."""
    out = []
    if WARN_REPRINT.search(t) and re.search(r"charizard|lugia|celebi|zapdos|groudon|mew|gengar|blastoise|venusaur", t, re.I):
        out.append("number also used by an anniversary reprint: look for a 25 or 30 stamp by the picture")
    if grade.startswith("CGC 10") or re.search(r"\bcgc\s*10\b", t, re.I):
        out.append("CGC 10: the label must say Pristine, Gem Mint is worth far less")
    if grade != "Raw":
        out.append("read the slab label in the photo (set, language, grader) and look the certificate up")
    else:
        out.append("ask for close photos of the back edges and corners")
        if JP_NO.search(t):
            out.append("Japanese No. cards share numbers between sets: match the set symbol")
    return out[:2]


def main():
    today = date.today()
    now = datetime.now(timezone.utc)
    L, S, EN = load("listings.json", {"items": []}), load("stores.json", {"items": []}), load("enrich.json", {})
    X, cats = EN.get("x") or {}, EN.get("cats") or []
    if not X:
        print("bestbuys: enrich.json missing, nothing written", file=sys.stderr)
        return
    try:
        today = date.fromisoformat(EN["day"])
    except Exception:
        pass
    H = load("history.json", {"ids": {}})["ids"]
    PHOTO = load("photocheck.json", {}).get("items") or {}
    CHECK = {k: v for k, v in load("best_check.json", {}).items() if v.get("at", "")[:10] >= (today - timedelta(days=30)).isoformat()}
    sus = load("values_suspect.json", {})
    sus = {(str(s.get("label")), s.get("grade")) for s in (sus.get("cards") if isinstance(sus, dict) else sus) or [] if isinstance(s, dict)}
    G = {}
    for c in load("values.json", {"cards": []})["cards"]:
        G.setdefault(c["label"], c)
    CORR = corrections()
    pawn = {str(n).lower() for n in L.get("pawn_sellers", [])}
    photos_kind = {s.get("shop"): s.get("photos") for s in S.get("shops", []) if s.get("photos")}

    rows, niche_pool = [], []
    for shop, items in ((0, L.get("items", [])), (1, [x for x in S.get("items", []) if x.get("available", True)])):
        for x in items:
            i, t = str(x.get("id")), x.get("title") or ""
            cc = x.get("country") or ""
            if cc in SKIP_CC or x.get("lot") or x.get("bulk") or x.get("sealed") or x.get("var") or x.get("sport"):
                continue
            flag = str(x.get("flag") or "")
            m = re.search(r"\d{9,15}", i)
            if m and m.group(0) in CORR:
                flag = CORR[m.group(0)] or flag
            elif not flag and unproven(x):
                flag = "slab?"
            ck = CHECK.get(i) or {}
            if ck.get("gone") or (ck.get("bad") and SLAB.search(t) is None):
                continue
            ph = PHOTO.get(i) or {}
            if ph.get("v") == "cheaper":
                continue
            p = land_aud(x)
            if not p:
                continue
            e, h = X.get(i) or [], H.get(i) or {}
            pl = landed_aud(x, p)
            v = e[5] if len(e) > 5 else None
            lab, _, grade = (e[6] if len(e) > 6 else "").rpartition(" · ")
            auc = "AUCTION" in (x.get("options") or [])
            try:
                # eBay's own listing date where known, else the day the feed first saw it
                age = (today - date.fromisoformat(min(d for d in (x.get("made"), (CHECK.get(i) or {}).get("made"), h.get("f"), today.isoformat()) if d))).days
            except Exception:
                age = 0
            hours = None
            if auc and x.get("ends"):
                try:
                    hours = (datetime.fromisoformat(str(x["ends"]).replace("Z", "+00:00")) - now).total_seconds() / 3600
                except Exception:
                    pass
                if hours is not None and hours <= 0:
                    continue
            r = {"x": x, "id": i, "t": t, "p": p, "pl": pl, "v": v, "lab": lab, "g": grade, "thin": bool(len(e) > 8 and e[8]), "cc": cc,
                 "seller": x.get("seller") or "", "auc": auc, "hours": hours, "age": age, "p0": h.get("p0") or p, "re": h.get("re"),
                 "bo": "BEST_OFFER" in (x.get("options") or []), "shop": shop, "photo": ph.get("v"), "flag": flag,
                 "url": x.get("url") or f"https://www.ebay.com.au/itm/{i}", "cond": ck.get("cc") or x.get("cardCondition") or "",
                 "checked": ck.get("at", ""), "low": e[3] if len(e) > 3 else None, "sw": e[9] if len(e) > 9 else "",
                 "vday": e[10] if len(e) > 10 else "", "cats": [cats[c] for c in (e[0] if e else []) if c < len(cats)]}
            modern = (MODERN.search(t) and not str(x.get("query") or "").startswith("+") and not shop) or SV_MEP.search(t)
            r["modern"] = bool(modern)
            niche_pool.append(r)
            if flag or not v or not grade:
                continue
            if grade == "Raw" and (x.get("nm") != 1 or cc == "CN" or PLAYED_CC.search(r["cond"])
                                   or PLAYED_T.search(re.sub(r"\bHP\s?\d+|\d+\s?HP\b", "", t)) or re.search(r"\bv?lp\b", t, re.I)):
                continue
            rows.append(r)

    # what a careful buyer should count the card as worth: sold value cut for Australia and for few sales, or the
    # next-cheapest live copy from someone else, whichever is lower
    asks = {}
    for r in rows:
        if not r["auc"]:
            asks.setdefault((r["lab"], r["g"]), []).append((r["pl"], r["seller"].lower(), r["id"]))
    for a in asks.values():
        a.sort()
    good = []
    for r in rows:
        r["ratio"] = r["pl"] / r["v"]
        try:
            r["vage"] = (today - date.fromisoformat(r["vday"])).days
        except Exception:
            r["vage"] = 0          # TCGplayer prices are read daily
        # TCGplayer's price with no PriceCharting sales behind it: often far over real sales for Japanese promos and old
        # reverse holos (Yokohama's Pikachu 283/SM-P: US$460 there, sells about US$200)
        r["tcg"] = not r["vday"]
        r["tcg_f"] = 1 if not r["tcg"] else TCG_ONLY
        r["auv"] = r["tcg_f"] * r["v"] * AU_RESALE * (THIN if r["thin"] else 1) * (STALE if r["vage"] > STALE_DAYS else 1)
        r["next"] = next((a[0] for a in asks.get((r["lab"], r["g"]), []) if a[1] != r["seller"].lower()), None)
        r["fair"] = min(r["auv"], r["next"]) if r["next"] else r["auv"]
        r["gap"] = r["fair"] - r["pl"]
        r["odd"] = odd_value((G.get(r["lab"]) or {}).get("g") or {}, base_g(r["g"])) or (r["lab"], r["g"]) in sus
        # a bid well under value is normal until an auction ends; a fixed price that low is nearly always the wrong card
        if not ((r["ratio"] < 0.4 and not r["auc"]) or r["odd"] or wrong_print(r) or r["modern"] or r["v"] < MIN_VALUE):
            good.append(r)

    def rank(r):
        """Dollars under the fair price, softened so one huge card doesn't bury the rest, less what makes it doubtful."""
        s = (r["gap"] ** 0.7) * (0.6 + r["gap"] / max(r["fair"], 1))
        s *= 0.55 if r["thin"] else 1
        if not r["shop"]:          # shop stock sits for months as a matter of course
            s *= 0.5 if r["age"] >= 30 else 0.7 if r["age"] >= OLD_DAYS else 1.15 if r["age"] <= 2 else 1
        s *= 1.15 if r["cc"] in ("AU", "NZ") else 1
        s *= 0.65 if r["next"] is None else 1
        s *= 1.15 if r["photo"] == "match" else 0.85 if r["photo"] in ("unsure", "other") else 1
        return s

    buys = sorted([r for r in good if not r["auc"] and r["gap"] >= max(MIN_GAP, 0.12 * r["fair"])], key=rank, reverse=True)
    offers = []
    for r in good:
        if r["auc"] or not r["bo"] or r["shop"] or r["v"] < 80 or (r["gap"] >= max(MIN_GAP, 0.12 * r["fair"])):
            continue
        post = r["pl"] - num(r["x"].get("price"))
        off = OFFER_AT * r["fair"] - max(post, 0)
        ask = num(r["x"].get("price"))
        cut = r["p"] < r["p0"] * 0.97
        if ask > 0 and OFFER_LOW * ask <= off <= 0.95 * ask and (cut or r["age"] >= OLD_DAYS) and r["thin"] is False:
            r["offer"], r["cut"], r["share"] = int(off // 5 * 5), cut, off / ask
            offers.append(r)
    offers.sort(key=lambda r: (r["cc"] not in ("AU", "NZ"), -(r["share"] + (0.1 if r["cut"] else 0)) * r["fair"] ** 0.25))
    # listed two months or more and open to offers: nobody else is racing for these, so there's time to check photos and haggle
    sit = []
    for r in good:
        ask = num(r["x"].get("price"))
        if r["auc"] or r["shop"] or not r["bo"] or r["age"] < SIT_DAYS or r["cc"] not in ("AU", "NZ", "JP") or not ask:
            continue
        top = OFFER_AT * r["fair"] - max(r["pl"] - ask, 0)
        if top >= SIT_LOW * ask and top >= 25:
            r["cut"] = r["p"] < r["p0"] * 0.97
            r["top"] = int(min(top, 0.95 * ask) // 5 * 5)
            r["start"] = int(max(0.75 * r["top"], 0.5 * ask) // 5 * 5)
            r["sshare"] = r["top"] / ask
            sit.append(r)
    sit.sort(key=lambda r: (r["cc"] not in ("AU", "NZ"), -(r["sshare"] + (0.15 if r["cut"] else 0) - (0.25 if r["thin"] or r["tcg"] else 0)) * r["fair"] ** 0.25))
    aucs = []
    for r in good:
        if r["auc"] and r["hours"] and r["hours"] <= AUC_HOURS and r["v"] >= 80 and r["g"] != "" and not (r["thin"] and r["next"] is None):
            gst = 1 if r["cc"] == "AU" else 1.1
            post = num(r["x"].get("post"))
            r["cap"] = int((AUC_CAP * r["fair"] / gst - post) // 5 * 5)
            if r["cap"] >= 30 and num(r["x"].get("price")) < 0.9 * r["cap"]:
                aucs.append(r)
    aucs.sort(key=lambda r: r["hours"])

    def uniq(rs, n, big):
        """One listing per card; n within the usual budget plus `big` dearer ones, so A$5,000 slabs don't crowd out the rest."""
        a = uniq1([r for r in rs if r["pl"] <= BUDGET], n) + uniq1([r for r in rs if r["pl"] > BUDGET], big)
        order = {r["id"]: k for k, r in enumerate(rs)}
        return sorted(a, key=lambda r: order[r["id"]])

    def uniq1(rs, n):
        seen, out = set(), []
        for r in rs:
            k = (r["lab"], r["g"])
            if k in seen:
                continue
            seen.add(k)
            out.append(r)
        return out[:n]

    # cards with no sold price: well under every other live copy (noprice.py)
    leads, asks = [], {}
    try:
        import noprice
        leads, asks = noprice.find(niche_pool)
        for r in leads:
            r["fair"], r["gap"] = r["np"][0][0], r["np"][0][0] - r["pl"]
    except Exception as e:
        print("::warning::no-price comparison failed:", str(e)[:200])

    # live check of the finalists
    from_page, calls = 0, 0
    cid, sec = os.environ.get("EBAY_CLIENT_ID"), os.environ.get("EBAY_CLIENT_SECRET")
    if cid and sec:
        try:
            from ebay_search import aspects, get_item, token
            tok = token(cid, sec)
        except Exception as e:
            tok = None
            print("bestbuys: no eBay token:", e, file=sys.stderr)
        fresh = (now - timedelta(hours=RECHECK_H)).strftime("%Y-%m-%dT%H:%MZ")
        # the daily summary's raw highlights get the same condition check with whatever calls are left
        hi = {str(h.get("id")) for c in load("digest.json", {}).get("categories", []) for h in c.get("hi", [])}
        queue = [r for r in uniq(buys, 60, 25) + uniq(offers, 30, 10) + uniq(sit, 45, 5) + leads[:40] + aucs[:30] + [r for r in rows if r["id"] in hi and r["g"] == "Raw"]
                 if not r["shop"] and (r["checked"] < fresh)]
        queue = list({r["id"]: r for r in queue}.values())
        for r in queue[:BEST_CHECKS] if tok else []:
            calls += 1
            rec = {"at": now.strftime("%Y-%m-%dT%H:%MZ")}
            try:
                it = get_item(tok, r["id"])
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    break
                if e.code == 404:
                    CHECK[r["id"]] = dict(rec, gone=1)
                    r["drop"] = "sold or ended"
                continue
            except Exception:
                continue
            av = [a.get("estimatedAvailabilityStatus") for a in it.get("estimatedAvailabilities") or []]
            if "OUT_OF_STOCK" in av:
                CHECK[r["id"]] = dict(rec, gone=1)
                r["drop"] = "sold"
                continue
            asp = aspects(it)
            cc = asp.get("card condition") or next((v for k, v in asp.items() if "condition" in k), "")
            rec["cc"] = r["cond"] = cc
            rec["made"] = (it.get("itemCreationDate") or "")[:10]
            from_page += 1
            if r["g"] == "Raw" and cc and PLAYED_CC.search(cc) and not RAW_OK.search(cc):
                rec["bad"] = 1
                r["drop"] = cc
            pr = it.get("currentBidPrice") or it.get("price") or {}
            if pr.get("value") and pr.get("currency", "AUD") == "AUD":
                new = num(pr["value"])
                if new and abs(new - num(r["x"].get("price"))) > 0.5:
                    r["pl"] += (new - num(r["x"].get("price")))
                    r["x"]["price"] = pr["value"]
                    r["gap"] = r["fair"] - r["pl"]
            CHECK[r["id"]] = rec
            r["checked"] = rec["at"]
    save("best_check.json", CHECK)
    dropped = [r for r in buys + offers + sit + aucs if r.get("drop")]
    buys = [r for r in buys if not r.get("drop") and r["gap"] >= max(MIN_GAP, 0.12 * r["fair"])]
    offers = [r for r in offers if not r.get("drop")]
    sit = [r for r in sit if not r.get("drop")]
    aucs = [r for r in aucs if not r.get("drop") and num(r["x"].get("price")) < 0.95 * r["cap"]]

    def entry(r):
        """What the page shows for one listing: the numbers, reasons for, reasons to be careful, what to look at."""
        pro, con = [], []
        if r["v"] and r["lab"]:
            if r["next"] and r["pl"] < r["next"]:
                pro.append(f"{round(100 * (1 - r['pl'] / r['next']))}% under the next-cheapest live copy (A${r['next']:,.0f})")
            if r["next"] is None:
                con.append("no other live copy to compare with")
            if r["thin"]:
                con.append("value rests on few sales")
            if r["photo"] == "match":
                pro.append("photo matches the card")
            elif r["photo"] in ("unsure", "other"):
                con.append("photo check couldn't confirm the card")
            if r["checked"] and r["cond"] and RAW_OK.search(r["cond"]):
                pro.append("eBay condition field says Near Mint")
            elif r["g"] == "Raw" and not r["cond"] and not r["shop"]:
                con.append("condition field not read yet")
            if r["low"] and r["pl"] <= r["low"] * 1.01 and not r["auc"]:
                pro.append("lowest price seen in 30 days")
            if r["age"] >= OLD_DAYS and not r["auc"] and not r["shop"]:
                con.append(f"unsold for {r['age']}+ days: look for the reason")
            if r["p"] < r["p0"] * 0.97 and not r["auc"]:
                pro.append(f"cut from A${r['p0']:,.0f}")
            if r.get("tcg"):
                con.append("value is TCGplayer's alone and can run high: check sold copies")
            if r.get("vage", 0) > STALE_DAYS:
                con.append(f"value last checked {r['vage']} days ago: look at recent sales")
            if str(r["x"].get("feedback")) in ("0", "0.0"):
                con.append("seller has no feedback yet")
            elif num(r["x"].get("feedback"), 100) < 98 and r["x"].get("feedback") not in (None, ""):
                con.append(f"seller feedback {r['x'].get('feedback')}%")
            if r["g"] == "Raw" and not r["shop"] and stock_photos(r["x"], photos_kind):
                con.append("few or stock photos")
        if not r["shop"] and r["x"].get("post") in (None, ""):
            con.append("postage not shown")
        o = {"id": r["id"], "t": r["t"][:120], "u": r["url"], "pl": round(r["pl"]), "cc": r["cc"], "s": r["seller"], "g": r["g"],
             "age": r["age"], "pro": pro, "con": con, "look": advice(r["t"], r["g"] or "Raw"), "bo": 1 if r["bo"] else 0}
        if r["v"] and r["lab"]:
            if r.get("tcg"):
                o["tcg"] = 1             # pi_prices.py asks for a sold price first
            o.update(v=r["v"], lab=re.sub(r"\s+", " ", r["lab"])[:80], fair=round(r["fair"]), gap=round(r["gap"]), sw=r["sw"],
                     resale=round(r["v"] * r.get("tcg_f", 1) * (THIN if r["thin"] else 1) * SELL_KEEP - r["pl"]))
        serious = [c for c in con if not c.startswith("postage")]
        o["tier"] = 1 if (r["next"] if "next" in r else None) and not serious else 2 if len(serious) <= 1 else 3
        return o

    B = [entry(r) for r in uniq(buys, 60, 25)]
    O = [dict(entry(r), offer=r["offer"], ask=round(num(r["x"].get("price"))), pct=round(100 * r["offer"] / max(1, num(r["x"].get("price"))))) for r in uniq(offers, 40, 20)]
    Z = [dict(entry(r), offer=r["top"], start=min(r["start"], r["top"]), ask=round(num(r["x"].get("price"))), pct=round(100 * r["sshare"])) for r in uniq(sit, 60, 10)]
    for z in Z:
        z["con"] = [c for c in z["con"] if not c.startswith("unsold for")]
        serious = [c for c in z["con"] if not c.startswith("postage")]
        z["tier"] = 1 if not serious else 2 if len(serious) == 1 else 3
    A = [dict(entry(r), cap=r["cap"], bid=round(num(r["x"].get("price")), 2), bids=r["x"].get("bids") or 0, ends=r["x"].get("ends")) for r in aucs[:50]]

    NP = []
    for r in leads:
        hit = None if r.get("drop") else noprice.judge(r["pl"], r["seller"], r["others"])
        if hit:
            o = entry(r)
            e = noprice.entry(r["t"], r["pl"], hit)
            NP.append(dict(o, **{k: e[k] for k in ("next", "n", "sw", "tier")}, pro=e["pro"] + o["pro"], con=e["con"]
                           + o["con"]
                           + ([f"unsold for {r['age']}+ days: look for the reason"] if r["age"] >= OLD_DAYS else [])))

    # several fair cards from one seller: one postage bill, and a reason to ask for a combined price
    by = {}
    for r in good:
        if not r["auc"] and not r["shop"] and not r.get("drop") and r["pl"] <= 1.02 * r["fair"] and r["cc"] in ("AU", "NZ", "JP"):
            by.setdefault(r["seller"], {}).setdefault((r["lab"], r["g"]), r)
    Bn = []
    for s, d in by.items():
        rs = sorted(d.values(), key=lambda r: -r["gap"])
        if len(rs) >= 3:
            post = sorted(num(r["x"].get("post")) for r in rs)
            Bn.append({"s": s, "cc": rs[0]["cc"], "n": len(rs), "sum": round(sum(r["pl"] for r in rs)), "fair": round(sum(r["fair"] for r in rs)),
                       "post": round(sum(post) - (post[-1] if post else 0)), "bo": sum(r["bo"] for r in rs), "cards": [entry(r) for r in rs[:12]]})
    Bn.sort(key=lambda b: (b["cc"] == "JP", -(b["fair"] - b["sum"] + b["post"])))

    # niches: newest first, with a value where there is one
    art = load("artists.json", {}).get("Yuka Morii", {})

    def morii(t):
        m = re.search(r"\b0*([a-z]{0,2}\d{1,3}[a-z]?)\s*/\s*0*(\d{2,3})\b", t.lower())
        n = re.sub(r"[^a-z]", "", t.lower().replace("é", "e"))
        return bool(re.search(r"\bmorii\b", t, re.I) or (m and not re.search(r"japan|jpn|\bjp\b", t, re.I)
                                                        and any(w and w in n for w in art.get(m.group(1) + "/" + m.group(2), []))))
    N = []
    for name, rx, tip in NICHE:
        hit = []
        for r in niche_pool:
            f = r["flag"]
            if f and not (name == "Factory errors" and re.search(r"cut|ink|crimp", f)):
                continue
            if r["modern"] or r["pl"] < 8 or re.search(r"\b(proxy|custom|replica|fan ?art|orica|metal)\b", r["t"], re.I):
                continue
            if (re.search(rx, r["t"], re.I) if rx else morii(r["t"])):
                hit.append(r)
        def key(r):
            under = bool(r["v"] and r.get("fair") and not r.get("odd") and 0.4 * r["v"] <= r["pl"] <= r["fair"])
            return (not under, r["cc"] not in ("AU", "NZ"), r["age"], r["pl"])
        for r in hit:
            r.setdefault("next", None)
        hit.sort(key=key)
        out, seen = [], set()
        for r in hit:
            k = re.sub(r"\W+", "", r["t"].lower())[:40]
            if k not in seen:
                seen.add(k)
                ok = r.get("fair") and not r.get("odd")
                en = entry(r) if ok else {"id": r["id"], "t": r["t"][:120], "u": r["url"], "pl": round(r["pl"]), "cc": r["cc"], "s": r["seller"], "age": r["age"]}
                out.append(en)
        if out:
            N.append({"name": name, "tip": tip, "live": len(hit), "au": sum(r["cc"] in ("AU", "NZ") for r in hit), "items": out[:24]})

    # price book: each card and grade with a sold value and a live copy
    book = {}
    for r in rows:
        if r["auc"] or r["ratio"] < 0.4 or r.get("drop"):
            continue
        b = book.setdefault((r["lab"], r["g"]), {"v": r["v"], "thin": r["thin"], "n": 0, "odd": r["odd"], "au": None, "any": None, "low": r["low"], "sw": r["sw"], "auv": r["auv"]})
        b["n"] += 1
        b["low"] = min(x for x in (b["low"], r["low"], r["pl"]) if x)
        for k, okc in (("au", r["cc"] in ("AU", "NZ")), ("any", True)):
            if okc and (b[k] is None or r["pl"] < b[k][0]):
                b[k] = [round(r["pl"]), r["url"].replace("https://www.ebay.com.au/itm/", ""), r["cc"]]
    PB = []
    for (lab, g), b in book.items():
        c = G.get(lab) or {}
        slug = ((c.get("pc") or "").split("/") + ["", "", ""])[2]
        PB.append([re.sub(r"\s+", " ", lab)[:80], g, b["v"], (1 if b["thin"] else 0) + (2 if b["odd"] else 0), b["au"], b["any"],
                   round(b["low"]) if b["low"] else None, b["n"], re.sub(r"^pokemon-", "", slug).replace("-", " "), c.get("pc") or ""])
    PB.sort(key=lambda r: r[0])

    gen = {"day": today.isoformat(), "at": now.strftime("%Y-%m-%dT%H:%MZ"), "ebay": L.get("generated")}
    counts = {"looked": len(rows), "listings": len(niche_pool), "checked": sum(1 for b in B if "eBay condition field says Near Mint" in b["pro"] or CHECK.get(b["id"])),
              "calls": calls, "dropped": len(dropped)}
    save("best.json", {**gen, "counts": counts, "buys": B, "offers": O, "sitting": Z, "auctions": A, "bundles": Bn[:25], "niche": N, "noprice": NP[:60],
                       "dropped": [{"t": r["t"][:90], "why": r["drop"], "u": r["url"]} for r in dropped if r["drop"] not in ("sold", "sold or ended")][:15]})
    save("prices.json", {**gen, "cards": PB, "asks": asks})

    f = lambda n: f"A${n:,.0f}"
    md = [f"# Best buys {today.isoformat()}", f"{counts['looked']:,} valued listings compared; {counts['dropped']} finalists dropped after their eBay page was read.", ""]
    md.append("## Best buys")
    for b in [b for b in B if b["pl"] <= BUDGET][:25]:
        md.append(f"- {'★ ' if b['tier'] == 1 else ''}{f(b['pl'])} landed, fair price {f(b['fair'])} ({b['g']}) — {b['t']} ({b['cc']}, {b['s']}) · for: {'; '.join(b['pro']) or 'price'} · careful: {'; '.join(b['con']) or 'nothing found'} {b['u']}")
    md.append("\n## Worth an offer")
    for b in [b for b in O if b["pl"] <= BUDGET][:15]:
        md.append(f"- offer up to {f(b['offer'])} on {f(b['ask'])} ({b['pct']}%) — {b['t']} ({b['g']}, {b['cc']}, {b['s']}) {b['u']}")
    md.append(f"\n## Sitting {SIT_DAYS}+ days and open to offers")
    for b in Z[:25]:
        md.append(f"- start {f(b['start'])}, up to {f(b['offer'])} on {f(b['ask'])}, {b['age']} days — {b['t']} ({b['g']}, {b['cc']}, {b['s']}) · careful: {'; '.join(b['con']) or 'nothing found'} {b['u']}")
    md.append("\n## No sold price on file: well under every other copy (check sold prices first)")
    for b in [b for b in NP if b["pl"] <= BUDGET][:20]:
        md.append(f"- {f(b['pl'])} landed, next copy {f(b['next'])} from {b['n']} other sellers — {b['t']} ({b['g']}, {b['cc']}, {b['s']}) {b['u']}")
    md.append("\n## Auctions ending soon")
    for b in A[:20]:
        md.append(f"- top bid {f(b['cap'])} before postage, now {f(b['bid'])} with {b['bids']} bids — {b['t']} ({b['g']}, {b['cc']}) ends {b['ends']} {b['u']}")
    md.append("\n## Several fair cards from one seller")
    for b in Bn[:10]:
        md.append(f"- {b['s']} ({b['cc']}): {b['n']} cards, {f(b['sum'])} landed against {f(b['fair'])} fair price" + (f"; up to {f(b['post'])} postage saved if combined" if b["post"] >= 5 else ""))
    open(P("best.md"), "w", encoding="utf-8").write("\n".join(md) + "\n")
    print(f"bestbuys: {len(rows)} valued rows, {len(B)} buys, {len(O)} offers, {len(Z)} sitting, {len(A)} auctions, {len(Bn)} sellers, {len(PB)} price-book rows; {calls} calls, {len(dropped)} dropped")


if __name__ == "__main__":
    main()
