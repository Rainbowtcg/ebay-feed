"""PriceCharting helpers shared by megacash_prices.py and values_refresh.py.

- find_card(c): finds a card's own PriceCharting page, strict about name, number, set, language,
  reverse holo and 1st Edition (rather a "no match" than the wrong card)
- read_page(page): every price on the page — the six main grades, the full price list (Grade 1-6, CGC 10,
  SGC 10, BGS 10, CGC 10 Pristine...), and the dated sold listings behind each main grade
- value(...): the price to use for one grade, preferring the median of the last 90 days' sales
  (or of the last 30 days when that is lower)
"""
import html as H, re, statistics, time, urllib.parse
from datetime import date, timedelta

from pc_prices import get, parse, BASE, Blocked

NOISE = set("pokemon rare foil card tcg english eng the black star wotc promo -".split())
SET_SKIP = NOISE | set("psa cgc bgs tag ace ccic cic ags gem mint pristine japanese jpn edition 1st reverse holo "
                       "ultra secret full art alt illustration special hyper promo rev svp mep pokemon jp "
                       "vintage unlimited near nm old back card cards".split())

# main price table / sold-listing blocks on a PriceCharting card page -> our grade keys
MAIN = {"used": "raw", "cib": "g7", "new": "g8", "graded": "g9", "box-only": "g95", "manual-only": "g10"}
FULL_LABELS = {"ungraded": "raw", "grade 4": "g4", "grade 5": "g5", "grade 6": "g6", "grade 7": "g7", "grade 8": "g8", "grade 9": "g9", "grade 9.5": "g95", "psa 10": "g10"}
RECENT_DAYS, MIN_SALES = 90, 3
SHORT_DAYS, SHORT_MIN = 30, 2     # a falling card: a lower price over this many days, from this many sales, wins
# slug piece of a PriceCharting variant page -> words the shop/eBay title must contain to use it
VARIANTS = {"error": ["error"], "misprint": ["misprint"], "double-holo": ["double"], "no-symbol": ["symbol"],
            "staff": ["staff"], "prerelease": ["prerelease"], "w-stamp": ["stamp"], "stamped": ["stamp"],
            "master-ball": ["master"], "poke-ball": ["poke", "ball"], "eb-games": ["eb"], "gamestop": ["gamestop"],
            "pokemon-center": ["center"], "box-topper": ["topper"], "gold-border": ["gold", "border"],
            "red-cheeks": ["red", "cheeks"], "general-mills": ["general", "mills"], "city-championships": ["championships"],
            "pokemon-day": ["day"], "wotc-league": ["league"], "jumbo": ["jumbo"], "cosmos": ["cosmos"]}
JUNK = re.compile(r"\b(lot|bundle|proxy|custom|reprint|replica|orica|fake|damaged|creased|digital|code card|empty)\b", re.I)
# raw sales: PriceCharting's "ungraded" list mixes every condition, so for a NM raw price drop played copies and
# prefer listings that say NM. Card names like "Gengar EX" are why plain "EX" isn't treated as Excellent.
PLAYED = re.compile(r"\b(LP|MP|HP|DMG|played|lightly|moderately|heavily|poor|excellent|exc|good condition|"
                    r"worn|wear|whitening|scratch(?:es|ed)?|crease[sd]?|bent|water|stain(?:ed)?|ink|writing|"
                    r"\(EX\)|\[EX\]|EX condition|EX/NM|EX-NM|NM/EX|NM-EX)\b", re.I)
# still-sealed promos and whole boxed sets sit in the same "ungraded" list and cost several times a loose card
# (Pokepark's Latios: US$157-199 sealed, about US$35 loose), so they never set the raw price.
BOXED = re.compile(r"\b(?:factory |still |brand new )?sealed\b|\bunopened\b|\bstamp\s*(?:box|bx)\b|"
                   r"\b(?:complete|full|box(?:ed)?)\s+set\b|\bwith (?:box|binder|folder|stamps?)\b|\bw/\s?(?:box|binder|folder|stamps?)\b", re.I)
NMWORDS = re.compile(r"near[ -]?mint|\bNM\b|\bM/NM\b|\bNM/M\b|\bmint\b|pack fresh", re.I)


# Japanese sets: the names eBay sellers use (English set names, Neo 1-4, e1-e5, DP codes) -> PriceCharting's set page(s).
# A Japanese title that names one of these is matched only against those PriceCharting sets, and the set words in the title
# (which rarely match PriceCharting's Japanese set names) no longer have to appear in the page path.
JP_SETS = [
    (r"base expansion pack|\bexpansion pack\b(?!.*expedition)|\bbase set\b|\boriginal base\b", ["pokemon-japanese-expansion-pack"], ["base set", "expansion pack"]),
    (r"\bjungle\b", ["pokemon-japanese-jungle"], ["jungle"]),
    (r"\bfossil\b|mystery of the fossils", ["pokemon-japanese-mystery-of-the-fossils"], ["fossil"]),
    (r"rocket gang strikes back|team rocket returns", ["pokemon-japanese-rocket-gang-strikes-back"], ["rocket gang strikes back", "team rocket returns"]),
    (r"\brocket gang\b|\bteam rocket\b(?!'s)", ["pokemon-japanese-rocket-gang"], ["rocket gang", "team rocket"]),
    (r"leaders'? stadium|gym heroes|\bgym 1\b", ["pokemon-japanese-leaders'-stadium", "pokemon-japanese-leaders%27-stadium"], ["leaders stadium", "leaders' stadium", "gym heroes", "gym 1"]),
    (r"challenge from the darkness|gym challenge|\bgym 2\b", ["pokemon-japanese-challenge-from-the-darkness"], ["challenge from the darkness", "gym challenge", "gym 2"]),
    # just "Gym": either Gym set (the card name and number tell them apart)
    (r"\bgym\b", ["pokemon-japanese-leaders'-stadium", "pokemon-japanese-leaders%27-stadium", "pokemon-japanese-challenge-from-the-darkness"], ["gym"]),
    (r"gold,? silver,? (to )?(a )?new world|neo genesis|\bneo 1\b", ["pokemon-japanese-gold-silver-new-world"], ["neo genesis", "neo 1", "new world"]),
    (r"crossing the ruins|neo discovery|\bneo 2\b(?!.*premium)", ["pokemon-japanese-crossing-the-ruins"], ["neo discovery", "neo 2", "crossing the ruins"]),
    (r"awakening legends|neo revelation|\bneo 3\b", ["pokemon-japanese-awakening-legends"], ["neo revelation", "neo 3", "awakening legends"]),
    (r"darkness,? and to light|neo destiny|\bneo 4\b", ["pokemon-japanese-darkness-and-to-light"], ["neo destiny", "neo 4", "darkness and to light", "darkness, and to light"]),
    (r"premium file", ["pokemon-japanese-neo-premium-file", "pokemon-japanese-promo"], ["premium file"]),
    (r"southern islands?", ["pokemon-japanese-southern-islands"], ["southern island"]),
    (r"expedition|\be1\b", ["pokemon-japanese-expedition-expansion-pack"], ["expedition"]),
    (r"town on no map|\be2\b", ["pokemon-japanese-the-town-on-no-map"], ["town on no map"]),
    (r"wind from the sea|\be3\b", ["pokemon-japanese-wind-from-the-sea"], ["wind from the sea"]),
    (r"split earth|\be4\b", ["pokemon-japanese-split-earth"], ["split earth"]),
    (r"mysterious mountains|\be5\b", ["pokemon-japanese-mysterious-mountains"], ["mysterious mountains"]),
    (r"\bvs\b|pokemon vs", ["pokemon-japanese-vs"], ["vs"]),
    (r"shining darkness|\bdp3\b", ["pokemon-japanese-shining-darkness"], ["shining darkness", "dp3"]),
    (r"space[- ]time creation|\bdp1\b", ["pokemon-japanese-space-time"], ["space time", "space-time", "dp1"]),
    (r"soul ?silver collection|\bl1\b.*soul ?silver", ["pokemon-japanese-soulsilver-collection"], ["soulsilver collection", "soul silver collection"]),
    (r"heart ?gold collection", ["pokemon-japanese-heartgold-collection"], ["heartgold collection", "heart gold collection"]),
    (r"holon phantom", ["pokemon-japanese-holon-phantom"], ["holon phantom"]),
    (r"holon research", ["pokemon-japanese-holon-research"], ["holon research"]),
    (r"golden sky,? silvery ocean", ["pokemon-japanese-golden-sky-silvery-ocean"], ["golden sky"]),
    (r"legendary shine", ["pokemon-japanese-legendary-shine-collection"], ["legendary shine"]),
    (r"dream shine", ["pokemon-japanese-dream-shine-collection"], ["dream shine"]),
    (r"best of xy", ["pokemon-japanese-best-of-xy"], ["best of xy"]),
    (r"10th movie", ["pokemon-japanese-10th-movie-commemoration-promo"], ["10th movie"]),
    (r"11th movie", ["pokemon-japanese-11th-movie-commemoration-promo"], ["11th movie"]),
]
JP_SETS = [(re.compile(rx, re.I), slugs, keys) for rx, slugs, keys in JP_SETS]
SELLER_CODE = re.compile(r"^[a-z]{1,3}\d{2,3}$")   # stock codes sellers add to titles (FC37, EW87, B026, A582)


def jp_set(title):
    """(PriceCharting set slugs, title keys, words to drop from the name) for the first Japanese set a title names, else None."""
    t = re.sub(r"\bneo\s*-?\s*([1-4])\b", r"neo \1", title.lower().replace("'", "'"))
    for rx, slugs, keys in JP_SETS:
        m = rx.search(t)
        if m:
            return slugs, keys, set(re.findall(r"[a-z]+", m.group(0)))
    return None


def set_words(c):
    """Title words that should name the set (anything that isn't the card name, number, grade or filler)."""
    name = set(c["name"])
    num = (c.get("num") or "").lower().lstrip("0")
    t = c["title"].lower().replace("s&v", "scarlet violet").replace("'s", "s")
    ws = set(re.findall(r"[a-z0-9&]{3,}", t)) | set(c.get("keys") or [])
    return {w for w in ws - SET_SKIP - name if (w == "151" or (not w.isdigit() and w.lstrip("0") != num)) and not SELLER_CODE.match(w)}


def score(path, c):
    """0 = wrong card; higher = better fit."""
    p = urllib.parse.unquote(H.unescape(path)).split("?")[0].lower().rstrip("/").replace("'", "")
    parts = p.split("/")
    if len(parts) < 4 or not parts[2].startswith("pokemon"):
        return 0
    cset, slug = parts[2], parts[3]
    flat, sflat = slug.replace("-", ""), cset.replace("-", "")
    if c["jp"] != ("japanese" in cset):
        return 0
    long_words = [w.replace("'", "") for w in c["name"] if len(w) > 3]
    if long_words:  # every long name word in the card or set name, and at least one in the card name itself
        if not all(w in flat or w in sflat for w in long_words) or not any(w in flat for w in long_words):
            return 0
    elif c["name"] and c["name"][0] not in flat:
        return 0
    if c.get("num"):
        n = re.sub(r"[^a-z0-9]", "", c["num"].lower()).lstrip("0") or "0"
        tail = re.sub(r"[^a-z0-9]", "", slug.rsplit("-", 1)[-1]).lstrip("0") or "0"
        if tail != n and not flat.endswith(n):
            return 0
    if c["rev"] != ("reverse" in slug):
        return 0
    if c.get("sl") is not None and not c["jp"] and c.get("sl") != ("shadowless" in slug):
        return 0
    words = set(re.findall(r"[a-z0-9]+", " ".join([c.get("query") or ""] + list(c.get("name") or [])).lower()))
    hit = [v for v in VARIANTS if v in slug]  # PriceCharting variant pages (error, stamped, staff ...) only when
    if hit and not any(all(any(x.startswith(w) for x in words) for w in VARIANTS[v]) for v in hit):  # the title names one of them
        return 0
    bonus = 0.0
    if "1st-edition" in slug or "first-edition" in slug:
        if not c["first"]:
            if not c["jp"]:
                return 0
            bonus -= 0.5      # Japanese: unlimited wanted, keep the 1st Ed page only as a last resort
        else:
            bonus += 0.5
    elif c["first"] and not c["jp"]:
        return 0
    if c.get("promo"):        # promo numbers (81/SM-P, 57/ADV-P) are unique within the promo pages: no set words needed
        return (3 + bonus) if "promo" in cset and (slug == c["num"] or slug.endswith("-" + c["num"])) else 0
    if c.get("pcsets"):       # a Japanese title naming a known set: only that set's PriceCharting page(s) will do
        if cset not in [urllib.parse.unquote(H.unescape(x)).lower().replace("'", "") for x in c["pcsets"]]:
            return 0
        return 3 + bonus
    sw = set_words(c)
    hits = sum(w in sflat or w in flat or (len(w) > 5 and w[:5] in sflat) for w in sw)
    if sw and not hits:
        return 0  # the title names a set and this page is from a different one
    return 1 + hits + bonus


BLOCK_LIMIT = 5      # refusals in a row before a run stops asking PriceCharting's search
_blocks = 0


def search_blocked():
    return _blocks >= BLOCK_LIMIT


def _search(url):
    """PriceCharting's search page; after BLOCK_LIMIT refusals in a row it is left alone for the rest of the run."""
    global _blocks
    if search_blocked():
        raise Blocked("PriceCharting is refusing searches; will retry next run")
    try:
        out = get(url)
    except Blocked:
        _blocks += 1
        raise
    _blocks = 0
    return out


def find_card(c, ref=None):
    """(url, html) of the card's PriceCharting page. ref: a known /game/ path to try first."""
    if ref and ref.startswith("/game/") and score(ref, c):
        try:
            final, page = get(BASE + ref)
            if 'id="price_data"' in page or "used_price" in page:
                return final, page
        except Exception:
            pass
        time.sleep(1.5)
    url = BASE + "/search-products?type=prices&q=" + urllib.parse.quote_plus(c["query"])
    final, page = _search(url)
    path = urllib.parse.urlparse(final).path
    if path.startswith("/game/") and ('id="price_data"' in page or "used_price" in page):
        if score(path, c):
            return final, page
    links = list(dict.fromkeys(H.unescape(l) for l in re.findall(
        r'href="(?:https://www\.pricecharting\.com)?(/game/pokemon[^"?#]+)"', page)))
    best = max(links, key=lambda l: score(l, c), default=None)
    if not best or not score(best, c):
        raise RuntimeError("no PriceCharting card fit" + (f" (top result {links[0]})" if links else ""))
    time.sleep(1.5)
    final, page = get(BASE + urllib.parse.quote(best, safe="/&-:"))
    return final, page


def _money(s):
    m = re.search(r"\$\s*([\d,]+(?:\.\d+)?)", s or "")
    return float(m.group(1).replace(",", "")) if m else None


def _text(s):
    return H.unescape(re.sub(r"<[^>]+>", " ", s or ""))


def full_prices(page):
    """The 'Full Price Guide' list: {'raw':.., 'grade 1':.., ..., 'cgc 10':.., 'sgc 10':.., 'bgs 10':..} in US$."""
    out = {}
    m = re.search(r'id="full[-_]prices".*?</table>', page, re.S) or re.search(r"Full Price Guide.*?</table>", page, re.S)
    if not m:
        return out
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(0), re.S):
        cells = [re.sub(r"\s+", " ", _text(x)).strip() for x in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
        if len(cells) >= 2:
            label = cells[0].lower()
            out[FULL_LABELS.get(label, label)] = _money(cells[1])
    return out


def sales(page):
    """Dated sold listings PriceCharting shows for each main grade: {'raw': [(date, US$, title)], 'g9': [...]}."""
    out = {}
    blocks = list(re.finditer(r'class="[^"]*completed-auctions-([a-z-]+)[^"]*"', page))
    for i, b in enumerate(blocks):
        key = MAIN.get(b.group(1))
        if not key:
            continue
        end = blocks[i + 1].start() if i + 1 < len(blocks) else len(page)
        chunk = page[b.end():end]
        rows = []
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", chunk, re.S):
            d = re.search(r"(20\d\d-\d\d-\d\d)", row)
            p = re.search(r'class="[^"]*js-price[^"]*"[^>]*>(.*?)<', row, re.S)
            if not d or not p or _money(p.group(1)) is None:
                continue
            t = re.search(r'class="[^"]*title[^"]*"[^>]*>(.*?)</td>', row, re.S)
            title = re.sub(r"\s+", " ", _text(t.group(1))).strip() if t else ""
            rows.append((d.group(1), _money(p.group(1)), title))
        out.setdefault(key, []).extend(rows)
    return out


def read_page(page, keep_days=180):
    main, name = parse(page)
    cut = (date.today() - timedelta(days=keep_days)).isoformat()
    sold = {k: [r for r in v if r[0] >= cut] for k, v in sales(page).items()}
    return {"name": name, "main": main, "full": full_prices(page), "sales": sold}


def value(info, key, today=None):
    """(US$ value, note) for one grade key. The usual price (see _value), or the last 30 days' price when there are
    2+ sales in that time and it is lower: the market fell after October 2026 and the longer windows lagged behind it.
    Only ever lowers a value. Tested on 4,196 later prices from October to December 2026: values more than 20% too high
    fell from 23% to 20% (graded) and 24% to 18% (raw), with the typical miss no worse. Using the 30-day price in both
    directions made graded values too high more often (27%), so rises still wait for the longer window."""
    today = today or date.today()
    v, note = _value(info, key, today)
    if not v or note.get("thin"):
        return v, note
    cut = (today - timedelta(days=SHORT_DAYS)).isoformat()
    near = [r for r in info["sales"].get(key, []) if r[0] >= cut]
    v2, n2 = _value({**info, "sales": {key: near}}, key, today, SHORT_MIN)
    if v2 and not n2.get("thin") and v2 < v:
        return v2, {**note, "basis": f"last {SHORT_DAYS} days' sales (falling)"}
    return v, note


def _value(info, key, today, min_sales=MIN_SALES):
    """(US$ value, note) for one grade key, from the last 90 days' sales (junk like lots and proxies left out).
    Graded: the median when there are 3+ sales. Raw: a NEAR MINT price, not an every-condition average:
    the median of NM-titled sales when there are 3+, otherwise the 75th percentile of sales with no played/damage
    words (NM copies sit in the upper part of that list). Under 3 usable sales: PriceCharting's own average (thin)."""
    cut = (today - timedelta(days=RECENT_DAYS)).isoformat()
    avg = info["main"].get(key) if key in info["main"] else info["full"].get(key)
    rows = [r for r in info["sales"].get(key, []) if r[0] >= cut and not JUNK.search(r[2])]
    last = max((r[0] for r in info["sales"].get(key, [])), default=None)
    if key == "raw":
        loose = [r for r in rows if not BOXED.search(r[2])]
        boxed, rows = len(rows) - len(loose), loose
        clean = [r for r in rows if not PLAYED.search(r[2])]
        nm = [r for r in clean if NMWORDS.search(r[2])]
        if len(nm) >= min_sales:
            return statistics.median(r[1] for r in nm), {"n90": len(nm), "last": last, "basis": "90-day NM median", "pc_avg": avg, "boxed": boxed}
        if len(clean) >= min_sales:
            q = sorted(r[1] for r in clean)
            return q[min(len(q) - 1, int(round(0.75 * (len(q) - 1))))], {"n90": len(clean), "last": last,
                    "basis": "90-day upper quarter (few NM-labelled sales)", "pc_avg": avg, "boxed": boxed}
        if not info["sales"]:
            return avg, {"n90": None, "last": None, "basis": "PriceCharting average (sales list not read)", "thin": avg is not None}
        return avg, {"n90": len(clean), "last": last, "basis": "PriceCharting average (mixed condition)", "thin": True}
    n = len(rows)
    if n >= min_sales:
        med = statistics.median(r[1] for r in rows)
        # a falling card: when the last few sales (3+ in 45 days) sit under the 90-day median, they are the price
        # (Typhlosion No.157 PSA 10 made US$1,100+ in September and US$263-650 from November)
        near = [r[1] for r in rows if r[0] >= (today - timedelta(days=45)).isoformat()]
        if len(near) >= min_sales and statistics.median(near) < med:
            return statistics.median(near), {"n90": n, "last": last, "basis": "45-day median (falling)", "pc_avg": avg}
        return med, {"n90": n, "last": last, "basis": "90-day median", "pc_avg": avg}
    if not info["sales"]:
        return avg, {"n90": None, "last": None, "basis": "PriceCharting average (sales list not read)", "thin": avg is not None and key in MAIN.values()}
    return avg, {"n90": n, "last": last, "basis": "PriceCharting average", "thin": True}