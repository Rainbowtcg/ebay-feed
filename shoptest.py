"""Tries out shops listed in shoptest.txt: can the shop scan read them, which collections hold Pokemon singles or slabs,
and how many older in-stock cards would it bring in? Read only. Writes shoptest.json; changes nothing in the feed."""
import json, re, time, html
from concurrent.futures import ThreadPoolExecutor
import store_scan as S

PAGES = 12
NAMES = re.compile(r"pok|pkm|single|\bxy|black.?white|\bex\b|wotc|vintage|heartgold|diamond|platinum|neo|base.?set|promo|radiant|generations|legendary", re.I)
SINGLES = re.compile(r"pok[eé]mon.*(single|graded|slab|psa|card)|single.*pok[eé]mon|graded|slab|psa", re.I)


def test(line):
    f = [x.strip() for x in line.split("|")]
    shop = {"domain": f[0], "name": f[0], "country": f[1], "currency": S.CUR[f[1]], "link": ""}
    r = {"domain": f[0], "platform": "", "errors": []}
    base = "https://" + f[0]
    try:
        cols = []
        for p in range(1, 9):
            more = S.get(f"{base}/collections.json?limit=250&page={p}", tries=2).get("collections") or []
            cols += more
            if len(more) < 250:
                break
            time.sleep(1)
        r["platform"] = "shopify"
    except Exception as e:
        r["errors"].append(f"shopify: {type(e).__name__} {str(e)[:80]}")
        try:
            cats = S.get(base + "/wp-json/wc/store/v1/products/categories?per_page=100", tries=2)
            r["platform"] = "woo"
            r["categories"] = [(c.get("slug"), c.get("name"), c.get("count")) for c in cats][:100]
        except Exception as e2:
            r["errors"].append(f"woo: {type(e2).__name__} {str(e2)[:80]}")
        return r
    r["n_collections"] = len(cols)
    named = [(c.get("handle") or "", c.get("title") or "", c.get("products_count")) for c in cols]
    r["pokemon"] = [n for n in named if SINGLES.search(n[0] + " " + n[1]) and not S.NOT_POKE_COLL.search(n[0] + " " + n[1])][:40]
    r["names"] = [f"{h}:{n}" for h, t, n in named if NAMES.search(h + " " + t)][:150]
    if "names" in f:                    # "domain | country | names": only list the collections
        return r
    try:
        r["auto"] = S.auto_collections(shop)
    except Exception as e:
        r["errors"].append(f"auto: {type(e).__name__}")
    # what the likeliest singles collection would bring in: an in-stock one first, then the auto picks
    tries = [h for h in ("pokemon-singles-instock", "pokemon-singles-in-stock") if any(h == n[0] for n in named)] or \
        [c for c in r.get("auto", [])][:4]
    r["read"] = {}
    for c in tries:
        h = c[4:] if c.startswith("raw:") else c
        st = {"products": 0, "in_stock": 0, "kept": 0, "kept_5up": 0, "pages": 0, "samples": []}
        try:
            for p in range(1, PAGES + 1):
                prods = S.get(f"{base}{'' if h == 'all' else '/collections/' + h}/products.json?limit=250&page={p}", tries=2).get("products") or []
                if not prods:
                    break
                st["pages"] = p; st["products"] += len(prods)
                for x in prods:
                    vs = [v for v in x.get("variants", []) if v.get("available")]
                    if not vs or S.JUNK.search(x.get("title", "")):
                        continue
                    st["in_stock"] += 1
                    S.note_photos(shop, [i.get("src") for i in x.get("images") or []])
                    if S.keep_raw(x["title"]):
                        st["kept"] += 1
                        v = vs[0]; price = float(v.get("price") or 0)
                        st["kept_5up"] += price >= 5
                        if price >= 20 and len(st["samples"]) < 5:
                            st["samples"].append(f"{x['title']} [{v.get('title')}] {price}")
                time.sleep(S.PAUSE)
        except Exception as e:
            st["error"] = f"{type(e).__name__} {str(e)[:80]}"
        r["read"][c] = st
    r["photos"] = S.photo_label(f[0])
    return r


if __name__ == "__main__":
    lines = [l.split("#")[0].strip() for l in open("shoptest.txt", encoding="utf-8")]
    lines = [l for l in lines if l]
    with ThreadPoolExecutor(12) as ex:
        out = list(ex.map(test, lines))
    json.dump(out, open("shoptest.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for r in out:
        print(r["domain"], r["platform"], r.get("read"), r["errors"])
