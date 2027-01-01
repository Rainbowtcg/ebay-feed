"""Reads the public product catalogues of Australian and NZ card shops (Shopify and
WooCommerce stores publish them as JSON) and saves in-stock Pokemon singles to
stores.json, in the same item format as listings.json so the finder can treat
them alike. Read only: it never adds to a cart, buys or contacts anyone.
Shops are listed in shops.txt."""
import json, re, sys, time, html, http.client, urllib.error, urllib.request, urllib.parse, datetime
from concurrent.futures import ThreadPoolExecutor

UA = {"User-Agent": "Mozilla/5.0 (compatible; vintage-slab-finder/1.0; personal price tracker)",
      "Accept": "application/json"}
MAX_PAGES = 25          # per collection, 250 products per page on Shopify; "pages:40" on a shop's line raises it
WORKERS = 5             # shops read at the same time (each shop itself is still read one page at a time)
PAUSE = 1.5             # seconds between requests, to be polite
CUR = {"AU": "AUD", "NZ": "NZD", "JP": "JPY", "UK": "GBP"}
POST = {"AU": "12", "NZ": "25", "JP": "30", "UK": "50"}   # A$ postage estimates to Australia
POKE = re.compile(r"pok[eé]mon|pocket monsters|\bpsa\b|\bcgc\b|\bbgs\b|holo|1st edition|wotc", re.I)
JUNK = re.compile(r"\b(sleeves?|binder|deck box|playmat|toploader|case|figure|plush|booster pack|booster box|bundle|tin|elite trainer|etb|lot of|mystery|repack|proxy|custom|jumbo|oversi[sz]ed|magic|mtg|yu-?gi-?oh|one piece|lorcana|dragon ball|flesh and blood|digimon|sports?|nba|nfl|afl)\b", re.I)


def get(url, tries=3):
    """Polite GET: retries dropped connections and server errors, gives up at once on a clear refusal."""
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if (e.code < 500 and e.code != 429) or attempt == tries - 1:
                raise
            if e.code == 429:        # "slow down": wait as long as the shop asks, up to a minute
                try:
                    time.sleep(min(60, max(10, int(e.headers.get("Retry-After") or 20))))
                except ValueError:
                    time.sleep(20)
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError):
            if attempt == tries - 1:
                raise
        time.sleep(5 * (attempt + 1))


# Japanese shops (Hareruya 2): big catalogues of every card, so keep only what's worth a look:
# at least JP_MIN yen, not common/uncommon, not a lower-condition copy. Titles get "Japanese Pokemon" in front so the
# finder files them as Japanese cards. (Hareruya 2: a title with no condition note is condition A, i.e. near mint.)
JP_MIN = 1500
JP_LOW_RARITY = re.compile(r"\((C|U)\)")
JP_LOW_COND = re.compile(r"状態\s*[B-D]|condition\s*:?\s*[B-D]\b|\[[B-D]\]|【[B-D]】|played|damaged?|scratch|傷", re.I)


def jp_keep(r):
    try:
        price = float(r["price"])
    except (TypeError, ValueError):
        return False
    return price >= JP_MIN and not JP_LOW_RARITY.search(r["title"]) and not JP_LOW_COND.search(r["title"])


# Hareruya set codes -> the set names the card values use, so its rows get a value check (6 Dec 2026).
# Only codes whose set is certain; the rest stay as they are.
JP_SET_CODES = [(r"L1-r", "HeartGold Collection"), (r"L1-l", "SoulSilver Collection"), (r"L2", "Reviving Legends"),
                (r"L3", "Clash at the Summit"), (r"LL", "Lost Link"), (r"CP5", "Mythical & Legendary Dream Shine Collection"),
                (r"CP6", "20th Anniversary"), (r"CP1", "Double Crisis"), (r"XY/171", "Best of XY"), (r"EBB", "EX Battle Boost"),
                (r"XY2", "Wild Blaze"), (r"XY3", "Rising Fist"), (r"XY4", "Phantom Gate"), (r"XY6", "Emerald Break"),
                (r"XY7", "Bandit Ring"), (r"XY8-b", "Blue Shock"), (r"XY8-r", "Red Flash"), (r"XY9", "Rage of the Broken Heavens"),
                (r"XY10", "Awakening Psychic King"), (r"BW4", "Dark Rush"), (r"BW7", "Plasma Gale"), (r"BW9", "Megalo Cannon"),
                (r"e1", "Expedition Expansion Pack"), (r"neo1", "Gold, Silver, New World"), (r"DPt1", "Galactic's Conquest"),
                (r"DPt2", "Bonds to the End of Time"), (r"DPt3", "Beat of the Frontier"), (r"DPt4", "Advent of Arceus")]
JP_SET_RX = [(re.compile(r"\[" + c + r"(?:-M)?\]"), n) for c, n in JP_SET_CODES]


def jp_tidy(r):
    for rx, name in JP_SET_RX:
        if rx.search(r["title"]) and name.lower() not in r["title"].lower():
            r["title"] += " " + name
            break
    if not re.search(r"japan", r["title"], re.I):
        r["title"] = "Japanese Pokemon " + r["title"]
    if not GRADED_RX.search(r["title"]):
        r["nm"] = 1   # lower-condition copies were already dropped (jp_keep): what's left is condition A, i.e. Near Mint
    return r


# Graded slabs on a Japanese Shopify shop that keeps them out of its series collections (Hareruya 2): read the shop's
# own search pages (PSA 10/9, BGS/CGC/TAG 10, in stock, cheapest first) and keep vintage-to-XY cards only (added 6 Dec 2026).
JP_MODERN_SET = re.compile(r"\[(S|SV|SM|M|SI)\d|\[(S|SV|SM|M)-?P\]|\[SVP?\]|\[SV\w*\]|\[S\d", re.I)
# "[PSA10] ...", "【BGS10 BL】...", "[CGC10 Pristine] ..." -> grader, grade, label extras, card
GRADE_TITLE = re.compile(r"^[【\[]\s*(PSA|BGS|CGC|TAG)\s*(10|9(?:\.5)?)\s*([^】\]]*)[】\]]\s*(.+)$", re.I)
# searches: PSA 10 and 9, and 10s only from BGS (incl. Black Label), CGC (incl. Pristine) and TAG (6 Dec 2026)
GRADED_SEARCHES = [("PSA10", "PSA", "10"), ("PSA9", "PSA", "9"), ("BGS10", "BGS", "10"), ("CGC10", "CGC", "10"), ("TAG10", "TAG", "10")]


def page_text(url):
    req = urllib.request.Request(url, headers={**UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return r.read().decode("utf-8", "replace")


def jp_graded(shop, max_pages=20):
    out, seen_t = [], set()
    base = f"https://{shop['domain']}/search"
    for qword, grader, g in GRADED_SEARCHES:
        for page in range(1, max_pages + 1):
            q = urllib.parse.urlencode({"q": qword, "type": "product", "sort_by": "price-ascending",
                                        "filter.v.availability": "1", "page": page})
            try:
                h = page_text(f"{base}?{q}")
            except Exception:
                break
            handles = list(dict.fromkeys(re.findall(r'href="(?:/en)?/products/([A-Za-z0-9_\-%]+)', h)))
            t = re.sub(r"(?is)<(script|style|svg|noscript)\b.*?</\1>", " ", h)
            t = html.unescape(re.sub(r"<[^>]+>", "\n", t))
            lines = [x.strip() for x in t.split("\n") if x.strip()]
            cards = []          # (title, yen) in page order
            for i, ln in enumerate(lines):
                m = GRADE_TITLE.match(ln)
                if not m:
                    continue
                if cards and cards[-1][0] == ln:
                    continue    # the same title printed twice for one card (image alt + link text)
                yen = None
                for nxt in lines[i + 1:i + 12]:
                    pm = re.search(r"[¥￥]\s*([\d,]+)", nxt)
                    if pm:
                        yen = float(pm.group(1).replace(",", ""))
                        break
                if yen:
                    cards.append((ln, yen))
            if not cards:
                break
            paired = len(handles) == len(cards)
            new = 0
            for k, (ln, yen) in enumerate(cards):
                mm = GRADE_TITLE.match(ln)
                if mm.group(1).upper() != grader or mm.group(2) != g or ln in seen_t:
                    continue    # every graded card on the page still counts for matching links to cards
                seen_t.add(ln); new += 1
                if JP_MODERN_SET.search(ln):
                    continue
                extra = re.sub(r"\bBL\b", "Black Label", mm.group(3).strip(), flags=re.I)
                name = mm.group(4)
                if paired:
                    url = f"https://{shop.get('link') or shop['domain']}/products/{handles[k]}"
                    pid = f"g{handles[k]}"
                else:   # couldn't match links to cards on this page: link a search for the card instead
                    url = f"{base}?" + urllib.parse.urlencode({"q": ln})
                    pid = "g" + re.sub(r"\W+", "-", ln)[:80]
                out.append(item(shop, pid, f"{grader} {g}{' ' + extra if extra else ''} {name}", yen, shop["currency"], True, url, ""))
            if not new:
                break
            time.sleep(PAUSE)
    return out


AUTO_RX = re.compile(r"graded|slab|psa|cgc", re.I)
POKE_RX = re.compile(r"pok[eé]mon", re.I)
SEALED_Q = ["elite trainer box", "pokemon elite trainer box", "pokemon booster box", "japanese booster box"]
SEALED_SKIP = re.compile(r"\b(psa|cgc|bgs|tag|ace|sgc)\s*\d|\bgraded\b|\bslab\b|acrylic|protector|magnetic|\bholder\b|storage|\bcase\b|empty|sleeve|binder|deck box|playmat|code card|\bpromo\b|opened|damaged|pre-?owned|\bsingle pack\b|\bbundle\b|\btin\b|\bmini\b|half box", re.I)


OTHER_GAME = re.compile(r"magic|\bmtg\b|yu-?gi|one piece|lorcana|flesh (and|&) blood|digimon|vanguard|riftbound|weiss|gundam|star wars", re.I)
PHOTOS = {}   # shop name -> image hints from its products
CAMERA_RX = re.compile(r"(^|[/_-])(img|dsc|dscn|dcim|pxl|photo|scan|pic|front|back)[-_ ]?\d*|\b(front|back)\b", re.I)
STOCK_RX = re.compile(r"_hires|tcgplayer|product_\d+|pokemontcg|_in_\d+x\d+|stock|\b(swsh|sv|sm|xy|bw)\d+[-_]\d+", re.I)


# file names given by card databases and shop systems (113748.jpg = TCGplayer id, 20260210_large_<id>, <id>_<id>.png): stock
# pictures when the shop also shows one picture per card. Mega Cash's own photos are numbered too, but come in twos and threes.
DB_RX = re.compile(r"^\d{4,7}(_[0-9a-f]{8}-[0-9a-f-]{27})?\.(jpe?g|png|webp)$|^\d{8,13}_large_|"
                   r"^[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}(_[0-9a-f-]{36})?\.|"
                   r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}_[0-9a-f]{8}-[0-9a-f-]{27}\.", re.I)


def note_photos(shop, srcs):
    srcs = [u for u in srcs if u]
    p = PHOTOS.setdefault(shop["name"], {"n": 0, "multi": 0, "camera": 0, "stock": 0, "db": 0, "samples": []})
    p["n"] += 1
    if not srcs:
        return
    name = srcs[0].split("?")[0].rsplit("/", 1)[-1]
    p["multi"] += len(srcs) >= 2
    p["camera"] += bool(CAMERA_RX.search(name))
    p["stock"] += bool(STOCK_RX.search(name))
    p["db"] += bool(DB_RX.search(name))
    if len(p["samples"]) < 6 and p["n"] % 7 == 1:
        p["samples"].append(srcs[0].split("?")[0])


def photo_label(name):
    """A best guess from image counts and file names. Nothing here looks at the pictures themselves."""
    p = PHOTOS.get(name)
    if not p or p["n"] < 5:
        return ""
    multi, cam, stock = p["multi"] / p["n"], p["camera"] / p["n"], p["stock"] / p["n"]
    if stock >= 0.25 or (p["db"] / p["n"] >= 0.25 and multi < 0.2):
        return "stock"
    if multi >= 0.5 or cam >= 0.25:
        return "real"
    if p["n"] >= 500 and multi < 0.1:
        return "stock"
    return "unclear"


def auto_collections(shop):
    """Finds a Shopify shop's graded Pokemon collections plus its raw singles / secret rare collections.
    Raw collections come back as "raw:<handle>" so their rows can be trimmed to older cards (keep_raw)."""
    cols = []
    for page in range(1, 5):         # big shops have more than one page of collections
        more = get(f"https://{shop['domain']}/collections.json?limit=250&page={page}").get("collections") or []
        cols += more
        if len(more) < 250:
            break
        time.sleep(PAUSE)
    named = [(c.get("handle") or "", c.get("title") or "") for c in cols]
    ht = lambda h, t: h + " " + t
    # graded: "Pokemon graded" collections, plus era-named graded collections ("WOTC Graded", "EX Ruby & Sapphire
    # Graded") whose titles don't say Pokemon. Umbrella Pokemon collections first, so a cap never drops them.
    both = [h for h, t in named if AUTO_RX.search(ht(h, t)) and not NOT_POKE_COLL.search(ht(h, t))
            and (POKE_RX.search(ht(h, t)) or ERA_COLL.search(ht(h, t)))]
    both.sort(key=lambda h: (not POKE_RX.search(h), len(h)))
    raw = [h for h, t in named if h not in both and (
             (POKE_RX.search(ht(h, t)) and re.search(r"single|card|secret|vintage|japanese|black.?white|plasma", ht(h, t), re.I))
             or re.search(r"secret.?rare|pokemon.?singles|vintage.?pokemon", ht(h, t), re.I)
             or (ERA_COLL.search(ht(h, t)) and re.search(r"single|card|raw", ht(h, t), re.I)))
           and not re.search(r"seal|box|pack|bulk|lot|accessor|supplies", ht(h, t), re.I)
           and not NOT_POKE_COLL.search(ht(h, t))
           and not MODERN_RX.search(t)]          # modern set-singles collections: keep_raw would drop every row anyway
    raw.sort(key=lambda h: len(h))               # umbrella collections ("pokemon-raw-singles") before narrow ones
    # WOTC-era raw collections ("Fossil WOTC Singles") are vintage throughout, and their product titles often don't
    # name the set, so they're read whole instead of trimmed by keep_raw
    named_t = dict(named)
    picked = both[:12] + [(h if VINTAGE_COLL.search(ht(h, named_t.get(h, ""))) else "raw:" + h) for h in raw[:6]]
    return picked or ["raw:all"]


NOT_POKE_COLL = re.compile(r"magic|mtg|yu-?gi|one.?piece|lorcana|dragon.?ball|digimon|riftbound|weiss|gundam|"
                           r"sport|nba|nfl|afl|soccer|football|panini|topps|marvel|star.?wars|flesh|hololive|cyberpunk", re.I)
ERA_COLL = re.compile(r"wotc|base.?set|jungle|fossil|team.?rocket|\bneo\b|neo.?era|original.?era|\bgym\b|e-?card|"
                      r"ex.?ruby|ruby.?sapphire|diamond|pearl|peal|platinum|heart.?gold|soul.?silver|hgss|black.?white|"
                      r"\bx-?y\b|x-y|sun.?moon|sword.?shield|scarlet.?violet|mega.?evolution", re.I)

VINTAGE_COLL = re.compile(r"wotc|base.?set|jungle|fossil|team.?rocket|\bneo\b|neo.?era|original.?era|\bgym\b|\be-?card\b", re.I)


# Raw singles collections are big and mostly modern: keep graded copies, and raw cards from older eras only.
GRADED_RX = re.compile(r"\b(PSA|CGC|BGS|BECKETT|ACE|TAG|SGC|ARK)\s*\d", re.I)
VINTAGE_RX = re.compile(r"base set|jungle|fossil|team rocket|gym (heroes|challenge)|\bneo\b|expedition|aquapolis|skyridge|"
    r"legendary collection|e-?card|\bex (ruby|sandstorm|dragon|team|hidden|firered|deoxys|emerald|unseen|delta|legend|holon|crystal|dragon|power)|"
    r"delta species|gold star|diamond|pearl|platinum|rising rivals|supreme victors|arceus|heartgold|soulsilver|hgss|unleashed|undaunted|triumphant|"
    r"call of legends|\bprime\b|lv\.?\s?x|black (&|and) white|emerging powers|noble victories|next destinies|dark explorers|dragons exalted|"
    r"dragon vault|boundaries crossed|plasma (storm|freeze|blast)|legendary treasures|radiant collection|\bxy\b|flashfire|furious fists|"
    r"phantom forces|primal clash|roaring skies|ancient origins|breakthrough|breakpoint|generations|fates collide|steam siege|evolutions|"
    r"double crisis|kalos|\brc ?\d{1,2}\s?/\s?(rc ?)?(25|32)\b|\bbw\d|\bbw-?p\b|cold flare|freeze bolt|plasma gale|spiral force|thunder knuckle|megalo cannon|dark rush|"
    r"psycho drive|hail blizzard|dragon blast|dragon blade|shiny collection|battle boost|red collection|1st edition|shining|"
    r"black star promo|wotc|\b(199[6-9]|200\d|201[0-7])\b", re.I)
MODERN_RX = re.compile(r"vmax|vstar|\bgx\b|scarlet|violet|sword|shield|\bswsh|\bsv\d|sun (&|and) moon|\bsm\d|mega evolution|"
    r"\b151\b|paldea|obsidian|paradox|temporal|twilight|shrouded|stellar|surging|prismatic|journey together|destined rivals|"
    r"black bolt|white flare|evolving skies|brilliant stars|astral|lost origin|silver tempest|crown zenith|celebrations|"
    r"hidden fates|shining fates|champion.?s path|vivid voltage|cosmic eclipse|unified minds|unbroken bonds|team up|lost thunder|"
    r"celestial storm|ultra prism|burning shadows|guardians rising|crimson invasion|forbidden light|dragon majesty|"
    r"\b20(1[89]|2\d)\b|reprint|25th|classic collection", re.I)


def keep_raw(title):
    if GRADED_RX.search(title):
        return True
    return bool(VINTAGE_RX.search(title)) and not MODERN_RX.search(title)


# condition options on sealed products that aren't a normal sealed box (Mayhem lists DMG / MI / FS, others "Damaged box" etc.)
SEALED_LESSER = re.compile(r"\b(dmg|damaged?|dent(ed)?|crush(ed)?|opened|open box|no shrink|unsealed|torn|ripped|mi|minor|imperfect(ion)?s?|"
                           r"b[- ]?grade|seconds?|scuff(ed)?|ding(ed)?|worn|faded|resealed|loose|empty|case of|\d+ ?x\b)", re.I)
SEALED_BEST = re.compile(r"\b(fs|factory sealed|sealed|new|mint|perfect|standard|default title)\b", re.I)


def sealed_option(shop, handle):
    """The price of a sealed product's normal option, from the shop's own product data.

    The search-suggest price is the cheapest option, which can be a damaged box. Returns (price, option name) or None
    when the product data can't be read (the suggest price is then kept)."""
    try:
        p = get(f"https://{shop['domain']}/products/{urllib.parse.quote(handle)}.js", tries=2)
    except Exception:
        return None
    vs = [v for v in (p.get("variants") or []) if v.get("available")]
    if not vs:
        return None
    named = lambda v: (v.get("title") or v.get("public_title") or "").strip()
    good = [v for v in vs if not SEALED_LESSER.search(named(v))]
    if not good:
        return None, ""                              # only damaged / imperfect boxes in stock
    best = [v for v in good if SEALED_BEST.search(named(v))] or good
    v = min(best, key=lambda v: v.get("price") or 0)
    cents = v.get("price") or 0
    return round(cents / 100, 2), ("" if named(v).lower() in ("", "default title", "default") else named(v))


def sealed_scan(shop):
    """Reads ETBs and booster boxes through a Shopify shop's public search suggestions."""
    out, seen = [], set()
    for q in SEALED_Q:
        url = (f"https://{shop['domain']}/search/suggest.json?q={urllib.parse.quote(q)}"
               "&resources%5Btype%5D=product&resources%5Blimit%5D=10")
        data = get(url, tries=2)
        for p in ((data.get("resources") or {}).get("results") or {}).get("products") or []:
            title = html.unescape(p.get("title") or "").strip()
            key = p.get("handle") or title
            if key in seen or not p.get("available"):
                continue
            seen.add(key)
            if not POKE_RX.search(title + " " + str(p.get("vendor") or "") + " " + str(p.get("type") or "")) or SEALED_SKIP.search(title) \
                    or re.search(r"yu-?gi-?oh|magic|\bmtg\b|one piece|lorcana|digimon|dragon ball|flesh and blood|weiss|union arena|star wars|gundam", title, re.I):
                continue
            kind = "ETB" if re.search(r"elite trainer|\betb\b", title, re.I) else "Box" if re.search(r"booster box|\bbooster display\b", title, re.I) else ""
            try:
                price = float(p.get("price") or p.get("price_min") or 0)
            except (TypeError, ValueError):
                continue
            if kind and price > 0:
                opt = sealed_option(shop, p.get("handle") or "") if p.get("handle") else None
                if opt is not None:
                    if opt[0] is None:
                        continue                     # only damaged / imperfect boxes left
                    price = opt[0]
                    if opt[1]:
                        title = f"{title} [{opt[1]}]"
                    time.sleep(PAUSE)
                link = p.get("url") or ""
                out.append({"title": title, "price": round(price, 2), "shop": shop["name"], "kind": kind, "pid": p.get("id") or key,
                            "lang": "JP" if re.search(r"japanese|\bjp\b", title, re.I) else "EN",
                            "url": f"https://{shop.get('link') or shop['domain']}{link.split('?')[0]}"})
        time.sleep(PAUSE)
    return out


def item(shop, pid, title, price, cur, ok, url, listed):
    return {"id": f"s-{shop['domain']}-{pid}", "title": html.unescape(title).strip(), "price": f"{price:.2f}",
            "currency": cur, "post": POST.get(shop["country"], "20"), "postCurrency": "AUD",
            "options": ["FIXED_PRICE"], "bids": 0, "ends": "", "condition": "", "country": shop["country"],
            "seller": shop["name"], "feedback": "", "url": url, "query": "store", "listed": listed or "",
            "available": ok}


def shopify(shop, coll):
    base = f"https://{shop['domain']}" + (f"/collections/{coll}" if coll and coll != "all" else "")
    out = []
    for page in range(1, shop.get("pages", MAX_PAGES) + 1):
        try:
            data = get(f"{base}/products.json?limit=250&page={page}")
        except Exception:
            if page == 1:
                raise
            break
        prods = data.get("products") or []
        if not prods:
            break
        for p in prods:
            vs = [v for v in p.get("variants", []) if v.get("available")]
            if not vs:
                continue
            text = " ".join([p.get("title", ""), p.get("product_type", ""), " ".join(p.get("tags", []) if isinstance(p.get("tags"), list) else [str(p.get("tags", ""))])])
            if coll in ("", "all") and (not POKE.search(text) or (OTHER_GAME.search(text) and not POKE_RX.search(text))):
                continue
            if JUNK.search(p.get("title", "")):
                continue
            note_photos(shop, [i.get("src") for i in p.get("images") or []])
            url = f"https://{shop.get('link') or shop['domain']}/products/{p.get('handle')}"
            listed = (p.get("published_at") or p.get("created_at") or "")[:10]
            named = [v for v in vs if (v.get("title") or "").strip().lower() not in ("", "default title", "default")]
            if len(vs) > 1 and named:
                # one row per in-stock option (usually condition: Near Mint, Lightly Played...), so a played copy's price
                # is never shown as if it were Near Mint
                for v in named:
                    price = float(v.get("price") or 0)
                    if price > 0:
                        r = item(shop, f"{p['id']}-{v.get('id')}", f"{p.get('title', '')} [{v.get('title')}]", price,
                                 shop["currency"], True, f"{url}?variant={v.get('id')}", listed)
                        out.append(r)
                continue
            price = min(float(v.get("price") or 0) for v in vs)
            if price <= 0:
                continue
            vt = (vs[0].get("title") or "").strip()
            title = p.get("title", "") + (f" [{vt}]" if vt.lower() not in ("", "default title", "default") else "")
            r = item(shop, p["id"], title, price, shop["currency"], True, url, listed)
            if shop["name"] == "Mega Cash" and vs[0].get("sku"):
                r["sku"] = str(vs[0]["sku"])   # stock number: cards bought in together share the part before the dash
            out.append(r)
        time.sleep(PAUSE)
    return out


def woo(shop, coll):
    base = f"https://{shop['domain']}/wp-json/wc/store/v1"
    cat = ""
    if coll and coll != "all":
        cats = get(f"{base}/products/categories?per_page=100")
        ids = [str(c["id"]) for c in cats if c.get("slug") == coll]
        if not ids:
            raise RuntimeError(f"category {coll} not found")
        cat = "&category=" + ids[0]
    out = []
    for page in range(1, shop.get("pages", MAX_PAGES) + 1):
        try:
            prods = get(f"{base}/products?per_page=100&page={page}{cat}")
        except Exception:
            if page == 1:
                raise
            break
        if not prods:
            break
        for p in prods:
            if not p.get("is_in_stock"):
                continue
            title = p.get("name", "")
            if coll in ("", "all") and not POKE.search(title):
                continue
            if JUNK.search(title):
                continue
            note_photos(shop, [i.get("src") for i in p.get("images") or []])
            pr = p.get("prices") or {}
            unit = int(pr.get("currency_minor_unit") or 2)
            price = int(pr.get("price") or 0) / (10 ** unit)
            if price <= 0:
                continue
            out.append(item(shop, p["id"], title, price, pr.get("currency_code") or shop["currency"], True,
                            p.get("permalink") or "", ""))
        time.sleep(PAUSE)
    return out


def scan_shop(s):
    """Reads one shop. Returns its rows, its sealed products and a status line."""
    items, sealed, seen, status = [], [], set(), []
    got, err = 0, ""
    colls = s["collections"]
    if s["platform"] == "shopify" and "sealed-only" not in colls:
        if "auto" in colls:   # "auto" alone, or added after named collections to pick up raw singles too
            try:
                named_c = [c for c in colls if c != "auto"]
                colls = named_c + [c for c in auto_collections(s) if c not in named_c and c[4:] not in named_c]
            except Exception as e:
                err = f"auto: {type(e).__name__} {str(e)[:100]}"
                colls = []
    if "sealed-only" in colls:
        colls = []
    graded_search = "graded-search" in colls
    colls = [c for c in colls if c != "graded-search"]
    floor = 0.0                          # "min:5" = leave out raw cards under that price (big general shops: cheap commons)
    for c in [c for c in colls if re.match(r"(min|pages):\d+$", c)]:
        colls.remove(c)
        if c.startswith("min:"):
            floor = float(c[4:])
        else:
            s["pages"] = int(c[6:])
    for c in colls:
        poke = c.startswith("poke:")     # mixed collection (all games' slabs): Pokemon rows only
        c = c[5:] if poke else c
        raw = c.startswith("raw:")
        c = c[4:] if raw else c
        try:
            rows = (shopify if s["platform"] == "shopify" else woo)(s, c)
        except Exception as e:  # one broken shop must not stop the rest
            err = f"{c}: {type(e).__name__} {str(e)[:120]}"
            continue
        if poke:
            # POKE also matches "PSA"/"holo", which every slab has, so ask for the game by name
            rows = [r for r in rows if re.search(r"pok[eé]mon|pocket monsters", r["title"], re.I) and not JUNK.search(r["title"])]
        if raw:
            rows = [r for r in rows if keep_raw(r["title"])]
        if floor:
            rows = [r for r in rows if float(r["price"]) >= floor or GRADED_RX.search(r["title"])]
        if s["country"] == "JP":
            rows = [jp_tidy(r) for r in rows if jp_keep(r)]
        for r in rows:
            if r["id"] in seen:
                continue
            seen.add(r["id"]); items.append(r); got += 1
    if graded_search:
        try:
            for r in jp_graded(s):
                r = jp_tidy(r)
                if r["id"] not in seen:
                    seen.add(r["id"]); items.append(r); got += 1
        except Exception as e:
            err = err or f"graded-search: {type(e).__name__} {str(e)[:100]}"
    # A listed collection that comes back empty has usually been renamed: look it up once.
    if got == 0 and s["platform"] == "shopify" and colls and "auto" not in s["collections"]:
        try:
            for c in auto_collections(s):
                raw = c.startswith("raw:")
                c = c[4:] if raw else c
                if c in colls:
                    continue
                for r in shopify(s, c):
                    if raw and not keep_raw(r["title"]):
                        continue
                    if r["id"] not in seen:
                        seen.add(r["id"]); items.append(r); got += 1
            if got:
                err = ""
        except Exception as e:
            err = err or f"auto: {type(e).__name__} {str(e)[:100]}"
    n_sealed = 0
    if s["platform"] == "shopify" and s["country"] in ("AU", "NZ"):
        try:
            found = sealed_scan(s)
            sealed += found
            n_sealed = len(found)
            # also as feed listings (Sealed category on the Feed tab, judged against RRP, with price history);
            # postage left blank so the price compares straight against RRP
            for f in found:
                r = item(s, f"sealed-{f['pid']}", f["title"], f["price"], s["currency"], True, f["url"], "")
                r.update(post="", sealed=f["kind"], lang=f["lang"])
                if r["id"] not in seen:
                    seen.add(r["id"]); items.append(r)
        except Exception as e:
            print(f"{s['name']}: sealed search failed: {type(e).__name__} {str(e)[:100]}")
    status.append({"shop": s["name"], "domain": s["domain"], "items": got, "sealed": n_sealed, "error": err,
                   "collections": [c for c in (colls if isinstance(colls, list) else [])],
                   "photos": photo_label(s["name"]), "photo_hints": PHOTOS.get(s["name"], {})})
    print(f"{s['name']}: {got} items, {n_sealed} sealed, photos {photo_label(s['name']) or 'n/a'} {err}")
    return items, sealed, status


def scan_safe(s):
    try:
        return scan_shop(s)
    except Exception as e:                       # one broken shop must not stop the rest
        print(f"{s['name']}: failed: {type(e).__name__} {str(e)[:120]}")
        return [], [], [{"shop": s["name"], "domain": s["domain"], "items": 0, "sealed": 0, "error": f"{type(e).__name__} {str(e)[:120]}",
                         "collections": [], "photos": "", "photo_hints": {}}]


REST_HOURS = 3     # a repeat run this soon after a good read uses that read instead of asking every shop again


def sealed_row(x):
    """A shop's sealed listing in stores.json, back in the shape sealed.json uses."""
    return {"title": x["title"], "price": float(x["price"]), "shop": x["seller"], "kind": x["sealed"],
            "pid": x["id"].rsplit("-", 1)[-1], "lang": x.get("lang", "EN"), "url": x["url"]}


def resting(path="stores.json"):
    """True when the shops shouldn't be asked now: a break in pause.txt, or a good read under REST_HOURS old.
    The stock lists stay exactly as they are; sealed.json is made from them for the finder page."""
    import pause
    try:
        d = json.load(open(path, encoding="utf-8"))
        age = (datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(d["generated"])).total_seconds() / 3600
        read = sum(1 for s in d["shops"] if s.get("items"))
    except Exception:
        return False
    till = pause.paused("shops")
    if not till and not (age < REST_HOURS and read >= len(d["shops"]) / 2):
        return False
    print(f"shops left alone: {'on a break until ' + till.isoformat() if till else f'read {age:.1f} h ago'}; keeping {len(d['items'])} items")
    json.dump({"generated": d["generated"], "items": [sealed_row(x) for x in d["items"] if x.get("sealed")]},
              open("sealed.json", "w", encoding="utf-8"), ensure_ascii=False)
    return True


HOLD_DAYS = 3      # how long a shop's last good stock list stays up when its website gives us nothing


def keep_last(items, status, seen, path="stores.json"):
    """Some days most shop websites refuse the scan (1 Jan 2027: 72 of 75). A shop that gives nothing keeps the stock it
    had at its last good read, marked held=<that day>, for HOLD_DAYS; before this, one refused scan wiped every shop."""
    today = datetime.datetime.now(datetime.timezone.utc).date()
    try:
        prev = json.load(open(path, encoding="utf-8"))
        day = str(prev.get("generated"))[:10]
    except Exception:
        return 0
    old = {}
    for x in prev.get("items") or []:
        old.setdefault(x.get("seller"), []).append(x)
    n = 0
    for st in status:
        if st["items"]:
            continue
        for x in old.get(st["shop"], []):
            held = x.get("held") or day
            try:
                if (today - datetime.date.fromisoformat(held)).days > HOLD_DAYS:
                    continue
            except ValueError:
                continue
            if x["id"] not in seen:
                seen.add(x["id"]); items.append(dict(x, held=held)); n += 1
                st["held"] = held; st["held_items"] = st.get("held_items", 0) + 1
    if n:
        print(n, "items kept from earlier scans for", sum(1 for s in status if s.get("held")), "shops that gave nothing this time")
    return n


def main(shop_file="shops.txt", out_file="stores.json"):
    shops = []
    for line in open(shop_file, encoding="utf-8"):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        f = [x.strip() for x in line.split("|")]
        domain, name, country, platform = f[0], f[1], f[2], f[3]
        colls = [c.strip() for c in (f[4] if len(f) > 4 else "all").split(",") if c.strip()]
        cur = f[5] if len(f) > 5 and f[5] else CUR.get(country, "AUD")
        link = f[6] if len(f) > 6 and f[6] else ""   # host for product links when the bare domain doesn't open pages
        shops.append({"domain": domain, "name": name, "country": country, "platform": platform,
                      "collections": colls, "currency": cur, "link": link})
    if out_file == "stores.json" and resting():
        return
    items, status, seen, sealed = [], [], set(), []
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(scan_safe, shops))
    for rows, boxes, st in results:              # merged in shops.txt order
        for r in rows:
            if r["id"] not in seen:
                seen.add(r["id"]); items.append(r)
        sealed += boxes
        status += st
    if out_file == "stores.json":
        keep_last(items, status, seen)
        sealed += [sealed_row(x) for x in items if x.get("held") and x.get("sealed")]
    out = {"generated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M+00:00"),
           "count": len(items), "shops": status, "items": items}
    json.dump(out, open(out_file, "w", encoding="utf-8"), ensure_ascii=False)
    if out_file != "stores.json":
        print(len(items), "items (test run)"); return
    json.dump({"generated": out["generated"], "items": sealed}, open("sealed.json", "w", encoding="utf-8"), ensure_ascii=False)
    print(len(items), "items from", len(shops), "shops")


if __name__ == "__main__":
    main(*sys.argv[1:3])      # "store_scan.py shops_new.txt stores_new.json" tries out new shops without touching the feed
