#!/usr/bin/env python3
"""Adds categories, price history and card values to the day's feed, and writes the daily summary.

Usage: python3 enrich.py            (in the repo folder, after ebay_search.py and store_scan.py)
Reads   listings.json, stores.json, queries.txt, values.json, history.json (yesterday's, optional)
Writes  history.json  30 days of prices per listing (first seen, lowest, previous day's price)
        enrich.json   per-listing extras that build_feed.py adds to feed.js for the finder page
        digest.json   per-category summary (counts + highlights) for the finder page
        digest.md     the same summary as text, for the daily phone summary
Read-only: never bids, buys or contacts anyone.
"""
import hashlib, json, os, re, sys
from datetime import datetime, timedelta, timezone
try:
    from zoneinfo import ZoneInfo
    SYD = ZoneInfo("Australia/Sydney")
except Exception:  # pragma: no cover
    SYD = timezone(timedelta(hours=11))
import feedlib
from feedlib import categories, QueryMatcher, card_key, grade_of, land_aud, lang_of, norm, set_of, SETS, REPRINT, VARIANTS, fix_spelling
try:
    from feedlib import landed_aud
except Exception:  # older feedlib: no GST
    def landed_aud(it, p=None):
        return land_aud(it) if p is None else p

HERE = os.path.dirname(os.path.abspath(__file__))
KEEP_DAYS = 30
PAWN_CAT = "Pawn shops"          # heading in queries.txt; also every listing from a pawn_sellers seller
TRUSTED_CAT = "Trusted sellers"  # heading in queries.txt; also every listing from a trusted_sellers.txt seller
SLAB_CAT = "Slab plays"          # played raw copies of cards whose low-grade slabs sell for more than raw + grading
CRACK_CAT = "Crack plays (AU graders)"   # CGA / OCE / TGA / Game Addict slabs priced under the raw card, or that pay cracked and sent to PSA
# Australian graders: their slabs sell for little more than the raw card, so they're valued as the raw card inside
AU_GRADER = re.compile(r"\b(CGA|OCE|TGA|GAG|game addict|card grading australia|tcg grading australia)\b", re.I)
AU_GRADE_WORDS = re.compile(r"\b(CGA|OCE|TGA|GAG|game addict|card grading australia|tcg grading australia|graded|slab(bed)?|"
                            r"gem\s*mint|gem\s*mt|mint|nm-?mt|pristine|black\s*label)(\s*-?\s*\d{1,2}(\.5)?)?\b|\b\d{1,2}(\.5)?\s*/\s*10\b|(?<![/\d])\b(10|9\.5|9|8\.5|8|7\.5|7)\b(?!\s*/)", re.I)
CRACK_UNDER = 0.80               # crack play: landed at or under 80% of the raw NM value, or ...
CRACK_UNDER_HI = 1.00            # ... at or under the raw NM value when the AU slab says 9 or higher (cleaner copy, some leniency)
AU_SLAB_GRADE = re.compile(r"\b(?:CGA|OCE|TGA|GAG|game addict)\b\D{0,15}?(10|9\.5|9|8\.5|8|7\.5|7|6|5)\b|"
                           r"\b(10|9\.5|9|8\.5|8)\b\D{0,12}\b(?:CGA|OCE|TGA|GAG)\b", re.I)
GRADE_CAT = "Grade plays"        # Near Mint raw copies where landed cost + grading is well under the PSA 9 price
BULK_CAT = "Modern SIR/SAR & IR/AR bulk"   # heading in queries.txt; @bulk listings (card-show stock, ranked per card)
LOTS_CAT = "Binders & lots"       # heading in queries.txt; @lots listings (never valued as single cards)
SEALED_CAT = "Sealed: ETBs & booster boxes"  # heading in queries.txt; also every shop ETB / booster box
# Australian RRPs (same as the Slab Finder page's NR_RRP): standard Elite Trainer Box, English 36-pack booster box
RRP = {"ETB": 100.0, "Box": 306.0}
GRADE_COST = 90                  # A$ per card to grade, all-in: PSA via an AU submitter + postage both ways + insurance
GEM_LIVE_KEEP = 8      # cheapest live NM raw copies kept per gem-rate target (one per seller)
AU_RESALE = 0.90                 # values are mostly US sales converted to A$; selling in Australia (thinner market, quick sale)
                                 # is counted at 90% of that. A patient Buy It Now sale here often does better: a bonus, not the plan
SELL_KEEP = 0.87 * AU_RESALE     # share of the US-converted value kept: Australian resale, then ~13% eBay fees
THIN_KEEP = 0.80                 # a grade whose value rests on under 3 recent sales (guide average) counts at 80%
SKIP_CC = {"US", "GB", "UK", "CA"}
AUCTION_HOURS = 24               # auctions ending within this many hours are shown when the bid is well under value
AUCTION_RATIO = 0.7              # ... at or under 70% of the card's value (landed, with GST)
NEO_NAME = {"1": " neo genesis", "2": " neo discovery", "3": " neo revelation", "4": " neo destiny"}
# Deal rules. Sold values come first; asking prices of other live copies are the second opinion,
# used on their own only when a card has no sold value (or one resting on few sales).
ASK_MIN = 3                      # other sellers with a live copy before asking prices mean anything
ASK_DEAL = 0.80                  # no sold value: at or under 80% of the next-cheapest other seller's copy is a highlight ...
ASK_FLOOR = 0.35                 # ... unless it's under 35% of the typical asking price (usually a different card, fake or damaged)
ASK_MIN_PRICE = 20               # asking-price-only highlights start at A$20 (cheaper cards are noise)
GRADE_MIN_NET = 40               # grade play: at least A$40 profit at PSA 9 after grading and fees ...
GRADE_MIN_SHARE = 0.30           # ... and at least 30% of the landed cost
GRADE_MAX_LOSS = 0.25            # ... and one grade lower loses no more than 25% of the landed cost
# Raw cards bought to grade (grade plays, gem buys) are judged on a realistic grade mix, not the best case.
# A seller's "NM" with real photos usually comes back an 8, often a 7, sometimes a 9; PSA 10 at the card's gem rate.
GRADE_MIX = {"modern": {"PSA 7": 0.30, "PSA 8": 0.50, "PSA 9": 0.20},
             "vintage": {"PSA 7": 0.40, "PSA 8": 0.45, "PSA 9": 0.15}}
# stock images, a single photo, or a shop known to use stock photos: nothing to check, so assume about a PSA 7
STOCK_MIX = {"modern": {"PSA 7": 0.60, "PSA 8": 0.40},
             "vintage": {"PSA 6": 0.40, "PSA 7": 0.45, "PSA 8": 0.15}}
MIN_UPSIDE = 100                 # grade plays / gem buys: at least A$100 profit even at PSA 9, or it isn't worth the risk
VINTAGE = {"BS", "B2", "JU", "FO", "TR", "G1", "G2", "N1", "N2", "N3", "N4", "SI", "LC", "EXP", "AQ", "SK", "e2", "e3", "e4", "e5", "VS", "WEB"}
OTHER_SLAB = re.compile(r"\b(ICG|AGS|CCIC|CIC|PCA|MNT|GMA|HGA|KSA|BCCG|AP grading|slabbed|graded)\b", re.I)
LOT_OLD_E = re.compile(r"wotc|wizards|199\d|base set|jungle|fossil|team rocket|gym (?:heroes|challenge)|\bneo\b|e-?card|expedition|"
                       r"aquapolis|skyridge|old back|1st edition|first edition|shadowless|gold star|lv\.?x|legendary collection|"
                       r"southern islands|\bholos?\b|binder|childhood|original", re.I)
NMWORD = re.compile(r"gem ?mint|\bNM\b|near mint|\bmint\b", re.I)
PLAYED_T = re.compile(r"\[(HP|MP|LP|DMG)\]|\b(HP|MP|LP|DMG)\b(?!\s?\d)|heavily|moderately|lightly played|\bplayed\b|damaged|creased?", re.I)
NEWER = re.compile(r"terastal|stellar|mega (evolution|dream)|\bm\d[a-z]?\b|mc battle|\b(mur|sar|sir|ar)\b|\b(2019|202\d)\b|\bex\b.*\b\d{3}/\d{3}\b", re.I)


def key_title(t):
    """"Neo 3" / "neo3" titles get the set's name, so the same-card key keeps Neo 2 and Neo 3 Houndoom No.229 apart.
    Misspelt and romanised Japanese names are corrected first, so "Charzard" and "Lizardon" are Charizard here too."""
    t = fix_spelling(t)
    m = re.search(r"\bneo ([1-4])\b", neo_n(norm(t)))
    return t + NEO_NAME[m.group(1)] if m and not set_of(t) else t


OTHER_TCG = re.compile(r"yu-?gi-?oh|magic|\bmtg\b|one piece|lorcana|digimon|dragon ball|flesh and blood|weiss|union arena|"
                       r"star wars|gundam|grand archive|sorcery|altered|riftbound|naruto|disney", re.I)


# not sealed product even though the title says "elite trainer box" / "booster box": a graded promo card that came in one,
# empty boxes, and display cases / protectors made for them
NOT_SEALED = re.compile(r"\b(PSA|CGC|BGS|BECKETT|TAG|ACE|SGC|GMA)\s*\d|\b(graded|slab|acrylic|protector|magnetic|display case|"
                        r"storage|holder|empty|promo card|code card|sleeves?|playmat|binder)\b", re.I)
# Japanese / Asian sets: their boxes are smaller and priced differently, so the English RRPs don't apply
JP_SEALED = re.compile(r"mega dream|high[- ]class|terastal festival|battle partners|night wanderer|super electric breaker|paradise dragona|"
                       r"stellar miracle|shiny treasure|raging surf|ancient roar|future flash|wild force|cyber judge|crimson haze|"
                       r"mask of change|clay burst|snow hazard|triplet beat|ruler of the black flame|vstar universe|vmax climax|"
                       r"incandescent arcana|paradigm trigger|lost abyss|dark phantasma|space juggler|time gazer|star birth|"
                       r"battle region|inferno x|mega brave|mega symphonia|glory of team rocket|heat wave arena|\b(?:sv|s|sm|m)\d{1,2}[a-z]\b|"
                       r"\b30 packs\b|\b10 packs\b", re.I)


def sealed_kind(x):
    """"ETB" / "Box" for sealed listings (eBay @sealed searches and shop sealed scans), else None."""
    k = x.get("sealed")
    t = x.get("title", "")
    if k in RRP and not OTHER_TCG.search(t) and not NOT_SEALED.search(t):
        return k
    return None


def rrp_value(x):
    """The RRP a sealed listing is judged against, as a card-style value (card, grade, A$), or None when no RRP applies:
    Japanese product, Pokemon Center ETBs, half/mini/enhanced boxes and anything that isn't a standard ETB or 36-pack box."""
    k = sealed_kind(x)
    t = x.get("title", "")
    if not k or OTHER_TCG.search(t) or JP_SEALED.search(t) or re.search(r"japan|\bjp\b|\bjpn\b|korean|chinese|pok[eé]mon center|\bpc\b|half|mini|enhanced|18 packs|bundle", t, re.I):
        return None
    name = "Elite Trainer Box" if k == "ETB" else "Booster box (36 packs)"
    return ({"label": name, "id": "rrp-" + k, "thin": [], "src": "Australian RRP", "words": [], "num": ""}, "RRP", RRP[k])


def search_words(c):
    """eBay search for a valued card: name words plus the number as sellers write it, e.g.
    hypno (8/62,008/062,fossil) 1st. English cards also add one set word as an alternative and the variant
    (1st Edition, shadowless, reverse holo, or leave those out when it's the plain card)."""
    n = str(c.get("num") or "")
    jp = c.get("lang") == "JP"
    if not (c.get("words") or n):
        return ""                             # nothing to search on: no link rather than a search for just "-reverse"
    if n.lower().startswith("no."):
        v = [str(int(n[3:])) if n[3:].isdigit() else n[3:], "no." + n[3:]]
    elif "/" in n:
        a, b = n.split("/", 1)
        v = [n]
        if a.isdigit() and b.isdigit():
            v += [f"{int(a)}/{int(b)}", f"{a.zfill(3)}/{b.zfill(3)}"]
    else:
        v = [n] if n else []
    keys = [k for k in (c.get("keys") or []) if k and " " not in k]
    if not jp and keys and "/" in n:
        v.append(keys[0])                     # sellers who write the set name but not the number
    v = list(dict.fromkeys(x for x in v if x))
    num = (v[0] if len(v) == 1 else "(" + ",".join(v) + ")") if v else ""
    extra = []
    if c.get("first"):
        extra.append("1st")
    if c.get("sl"):
        extra.append("shadowless")
    if c.get("rev"):
        extra.append("(reverse,rev)")
    elif not jp:
        extra.append("-reverse")
    if not jp and not c.get("first") and WOTC_KEYS.search(" ".join(c.get("keys") or []) + " " + c.get("label", "")):
        extra.append("-1st")                  # unlimited WotC: 1st Edition copies are a dearer, different card
    return " ".join(list(c.get("words") or []) + ([num] if num else []) + extra).strip()


WOTC_KEYS = re.compile(r"\b(base set|jungle|fossil|team rocket|gym|heroes|challenge|neo|genesis|discovery|revelation|destiny)\b", re.I)


NEO_N = [("neo 1 ", "N1"), ("neo 2 ", "N2"), ("neo 3 ", "N3"), ("neo 4 ", "N4")]  # Japanese Neo sets as PSA labels name them


def neo_n(t):
    """"neo2" / "neo-2" -> "neo 2", so PSA-label style set names count."""
    return re.sub(r"\bneo\s*-?\s*([1-4])\b", r"neo \1", t)


POKEDEX_SETS = {"BS", "JU", "FO", "TR", "G1", "G2", "N1", "N2", "N3", "N4", "SI", "VS", "WEB"}  # numbered No.xxx in Japan
CN_RAW_MIN = 0.6                 # raw cards from China under 60% of value: usually fakes, not highlighted
CHEAPER_ELSEWHERE = 1.2          # an under-value copy isn't a highlight when another seller has it 20%+ cheaper
UNDER_HI = round(0.85 * AU_RESALE, 3)   # a deal = 15%+ under the Australian resale value (90% of US-converted), not the US value
RAW_HI_GAP = 20                  # ... unless it's at least A$20 under its Australian resale value
RAW_HI_MIN = 50                  # raw singles under A$50 landed aren't highlighted as under-value deals (still listed on the page)
SUSPECT_MIN = 3                  # a value is "suspect" when 3+ live copies sit 15%+ under it ...
SUSPECT_MED = 0.75               # ... and the typical (median) live copy is under 75% of it
MODERN = re.compile(r'\b(2019|202\d)\b|\b151\b|\bsar\b|\bsir\b|\bsv\d|scarlet|violet|vmax|vstar|master ball'
                    r'|\b(sv\d*[a-z]?|s\d{1,2}[a-z]|m\d[a-z]|sm(1[0-2]|[5-9])[a-z]?|swsh\d*)\b|mega dream|phantasmal|sword|shield', re.I)
SV_MEP = re.compile(r"\b(sv-?p|svp|m-?p|mep)\b|black star promo.*\b(sv|mega)\b", re.I)   # hidden on the finder by default too
PRE = re.compile(r"\b(dark|light|shining|rocket's|team rocket's|gold star|crystal)\b", re.I)
# set names that contain those words ("Shining Darkness", "Darkness, and to Light") aren't Dark / Light / Shining cards
SET_PRE = re.compile(r"shining darkness|darkness,? and to light|challenge from the darkness|shining legends|shining fates|"
                     r"crystal guardians|crystal tower|light and darkness", re.I)


def pre_of(text):
    return {m.lower() for m in PRE.findall(SET_PRE.sub(" ", re.sub(r"light(ly)?[ -]?play(ed)?", "", text, flags=re.I)))}
NOSYM = re.compile(r"no[- ]?((set|jungle)[- ]?)?symbol|no[- ]?rarity|(without|missing) ((set|jungle) )?symbol|symbol[- ]?less", re.I)  # Jungle no-symbol, JP no-rarity
ODD = re.compile(r"premium file|vending|carddass|\bdeck\b|\bpromo\b|topsun|bandai|sticker|jumbo|oversized", re.I)
SLAB = re.compile(r"\b(PSA|CGC|BGS|BECKETT|ACE|TAG|SGC)(?=\d|\b)", re.I)   # "PSA10" counts too
REV = dict(VARIANTS)["rev"]
FIRST = dict(VARIANTS)["1st"]


PLAYED_EX = re.compile(r"\bexcellent\b|\bexc\b|\bEX\s?[-/+]\s?(NM|near mint)|\bEX\+|\bEXMT\b|\bEX-MT\b", re.I)
PLAYED_LP = re.compile(r"lightly played|\bLP\b|\[LP\]|light play|light wear|\bLP\+", re.I)
PLAYED_BAD = re.compile(r"moderately|heavily|\bMP\b|\[MP\]|\bHP\b(?!\s?\d)|\[HP\]|damaged?|\bdmg\b|creas|\bdent|\bbent\b|\bbend|\btear\b|"
                        r"\btorn\b|water|stain|\bpoor\b|\bas[- ]is\b|heavy wear|\bink\b|marked|writing|peel|ripped|\bcut\b|miscut|scratch", re.I)


PLAYED_MP = re.compile(r"moderately played|\bMP\b|\[MP\]", re.I)


def played_grade(title, flag, cc=""):
    """(grade to judge at, one grade lower, label) for an Excellent, Lightly or Moderately Played raw listing, else None.
    cc = eBay's Card Condition field when the item page was read (e.g. "Lightly played (Excellent)")."""
    t = re.sub(r"\bHP\s?\d+|\d+\s?HP\b", "", title)
    cc = str(cc or "").lower()
    if PLAYED_BAD.search(PLAYED_MP.sub(" ", t)) or re.search(r"heavily|damaged|poor", cc) or (
            flag.startswith("damage:") and not re.search(r"\b(lp|lightly|played|mp|moderately)$", flag)):
        return None
    if PLAYED_MP.search(t) or re.search(r"\b(mp|moderately)$", flag) or "moderately" in cc:
        return ("PSA 4", "PSA 3", "Moderately Played")
    if PLAYED_EX.search(t):
        return ("PSA 6", "PSA 5", "Excellent")
    if PLAYED_LP.search(t) or re.search(r"\b(lp|lightly)$", flag) or "lightly" in cc:
        return ("PSA 5", "PSA 4", "Lightly Played")
    return None


def nm_card(x, t, flag):
    """True when nothing says the raw card is below Near Mint: title, correction / page-check flag, or eBay's Card Condition."""
    cc = str(x.get("cardCondition") or "")
    if cc and not re.search(r"near mint|\bmint\b", cc, re.I):
        return False
    return not (played_grade(t, flag, cc) or PLAYED_BAD.search(re.sub(r"\bHP\s?\d+|\d+\s?HP\b", "", t))
                or str(flag).startswith("damage"))


def stock_photos(x, shop_photos):
    """No real photos to judge: a shop known to use stock images, or an eBay listing with a single photo."""
    if x.get("shop"):
        if RANKED_SHOP.search(str(x.get("seller") or "")) and x.get("nm") == 1:
            return False   # Hareruya / Card Rush inspect and rank condition themselves: their condition A stands in for photos (6 Dec 2026)
        return shop_photos.get(str(x.get("seller") or "")) == "stock"
    return int(x.get("imgs") or 2) <= 1


PAWN_NAME = re.compile(r"mega ?cash|cash ?converters|cash ?stop|cashies|pawn", re.I)
RANKED_SHOP = re.compile(r"hareruya|card ?rush", re.I)   # Japanese shops that rank condition honestly (A / B) with real photos
CARD_BIZ = re.compile(r"tcg|cards?\b|card[a-z]|collect|games|gaming|poke|slab|vault|empire|hobb|store|shop|trading|breaks", re.I)
SORTED_PREMIUM = 5   # PSA 9 worth 5x+ the raw price: a card shop would have graded any copy that looked like a 9


def seller_type(x, pawn_set):
    """Who's selling a raw card, which says how likely it was already sorted for grading:
    pawn — pawn shops / general sellers that price from a guide and don't sort: best odds of an unchecked copy
    ranked — Japanese shops with honest A/B condition ranks and real photos
    shop — card shops (shop feed, or eBay sellers that look like card businesses): they grade what looks like a 9
    private — everyone else"""
    s = str(x.get("seller") or "")
    if s.lower() in pawn_set or PAWN_NAME.search(s):
        return "pawn"
    if RANKED_SHOP.search(s):
        return "ranked"
    if x.get("shop") or CARD_BIZ.search(s):
        return "shop"
    return "private"


SELLER_LABEL = {"pawn": "pawn / general seller: likely unsorted", "ranked": "condition-ranked JP shop",
                "shop": "card shop", "private": "private seller"}


TEN_RX = re.compile(r"\b(psa|cgc|bgs|beckett|tag|sgc|ace)\s*(gem\s*mint|gem\s*mt|pristine|black\s*label)?\s*10\b(?!\s*(of|/|x)\b)|black\s*label", re.I)


def sort_risk_10(who, gv, pl, stock, tens):
    """sort_risk, then sellers who also list graded 10s move down one place (never above card shops)."""
    rank, judged7, label = sort_risk(who, gv, pl, stock)
    if tens and rank < 3:
        rank, label = max(rank + 1, 2), label + " · also lists graded 10s (likely grades their own)"
    return rank, judged7, label


def sort_risk(who, gv, pl, stock):
    """(rank for sorting, judged-near-PSA-7?, label). Lower rank = better odds the copy wasn't already sorted out."""
    p9 = grade_price(gv, "PSA 9")
    if who == "shop" and p9 and pl and p9 >= SORTED_PREMIUM * pl:
        return 3, True, f"card shop selling raw at under 1/{SORTED_PREMIUM} of the PSA 9 price: likely already passed over for grading"
    if stock:
        return 3, True, SELLER_LABEL[who] + ", stock / single photo"
    return {"pawn": 0, "private": 1, "ranked": 1, "shop": 2}[who], False, SELLER_LABEL[who]


PSA_ORDER = ["PSA 10", "PSA 9", "PSA 8", "PSA 7", "PSA 6", "PSA 5", "PSA 4", "PSA 3", "PSA 2", "PSA 1"]


def sane_gv(gv):
    """Grade values in order: a lower grade is never worth more than the grade above it (a thin PSA 8 sale over the PSA 9
    price is counted at the PSA 9 price). PSA 10s are left as they are: they're shown but never part of the profit sums."""
    gv = dict(gv or {})
    top = None
    for g in PSA_ORDER:
        if gv.get(g):
            if top is not None and gv[g] > top:
                gv[g] = top
            top = gv[g]
    return gv


def safe_gv(gv, thin):
    """Grade values with thin-sales grades counted at THIN_KEEP (used for every profit sum on raw cards to grade),
    then put in order (sane_gv)."""
    thin = set(thin or [])
    return sane_gv({g: (round(v * THIN_KEEP) if g in thin and v else v) for g, v in (gv or {}).items()})


def grade_price(gv, g):
    """Price at grade g, falling back to the next grade down (a missing PSA 6 is priced like a PSA 7 at most)."""
    order = ["PSA 10", "PSA 9", "PSA 8", "PSA 7", "PSA 6", "PSA 5", "PSA 4", "PSA 3", "Raw"]
    for h in order[order.index(g):]:
        if gv.get(h):
            return gv[h]
    return 0


def outcomes(gv, pl):
    """Net profit after grading and fees at PSA 7, 8 and 9."""
    return {g: round(grade_price(gv, g) * SELL_KEEP - GRADE_COST - pl) for g in ("PSA 7", "PSA 8", "PSA 9")}


def exp_net(gv, pl, vintage, stock, p9=None):
    """Expected net profit on the realistic grade mix (stock-photo listings judged near PSA 7). PSA 10s are left out
    (a bonus, not a plan). p9 = the card's real share of PSA 9-or-better grades from the pop report: hard cards get fewer 9s,
    the rest counted as 8s. A PSA 9 price over 4x the PSA 8 price (thin, spiky sales) is capped at 4x for this."""
    mix = dict((STOCK_MIX if stock else GRADE_MIX)["vintage" if vintage else "modern"])
    if p9 is not None and "PSA 9" in mix and p9 < mix["PSA 9"]:
        mix["PSA 8"] = mix.get("PSA 8", 0) + mix["PSA 9"] - p9
        mix["PSA 9"] = p9
    p8 = grade_price(gv, "PSA 8")
    def price(g):
        v = grade_price(gv, g)
        return min(v, 4 * p8) if g == "PSA 9" and p8 else v
    return round(sum(w * (price(g) * SELL_KEEP - GRADE_COST - pl) for g, w in mix.items()))


def p9_of(gem):
    """Share of graded copies at PSA 9 or 10, from the weekly gem-rate pop data, else None."""
    if gem and gem.get("total"):
        return min(1.0, ((gem.get("n9") or 0) + (gem.get("n10") or 0)) / gem["total"])
    return None


GEM_VINTAGE = re.compile(r"^(base-set|jungle|fossil|team-rocket$|gym-|neo-|legendary-collection|expedition|aquapolis|skyridge)")


def outcome_txt(o, ev, stock, who=""):
    s = lambda n: ("+" if n >= 0 else "−") + f"A${abs(n):,}"
    return (f"PSA 7 {s(o['PSA 7'])} · PSA 8 {s(o['PSA 8'])} · PSA 9 {s(o['PSA 9'])} · expected {s(ev)}"
            + (f" — {who}" if who else "") + (" (judged near PSA 7)" if stock else ""))


def gst_of(pl, p):
    return " incl. GST" if pl > p else ""


def hi_entry(i, x, t, p, pl, why, auc):
    """One digest highlight. p = price + postage; pl = what it costs delivered (with GST on overseas items)."""
    return {"id": i, "t": t[:90], "p": p, "pl": pl, "cc": x.get("country") or "", "seller": x.get("seller") or "",
            "url": x.get("url") or f"https://www.ebay.com.au/itm/{i}", "why": why, "auc": auc, "shop": 1 if x.get("shop") else 0,
            "post?": 1 if (x.get("post") in (None, "") and not x.get("shop")) else 0,
            "ck": "" if x.get("lot") else (card_key(key_title(t)) or "")}


def ebay_warnings(L):
    """Lines for the top of the summary when the day's eBay search didn't fully run."""
    out = []
    done, _, total = str(L.get("searches_done") or "").partition("/")
    try:
        done, total = int(done), int(total)
    except ValueError:
        done = total = None
    carried = int(L.get("carried_over") or 0)
    if done == 0 or L.get("calls") == 0:
        out.append(f"⚠ eBay search did not run: 0 of {total} searches. Every eBay listing below is carried over from an earlier day; "
                   "check the Search eBay step in GitHub Actions.")
    elif done is not None and total and done < total:
        out.append(f"⚠ eBay search incomplete: {done} of {total} searches ran; {carried:,} listings are carried over from an earlier day.")
    bad = L.get("bad_lines") or []
    if bad:
        out.append(f"⚠ eBay rejected {len(bad)} search line{'s' if len(bad) != 1 else ''} in queries.txt (fix or remove): " + " | ".join(bad[:5]))
    return out + ([""] if out else [])


def P(*a):
    return os.path.join(HERE, *a)


def load(name, default):
    try:
        return json.load(open(P(name), encoding="utf-8"))
    except Exception:
        return default


def day_of(iso):
    try:
        t = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except Exception:
        t = datetime.now(timezone.utc)
    return t.astimezone(SYD).date().isoformat()


# ---------------------------------------------------------------- card values
def vkey(val):
    """Same-card key for a value: the TCGplayer product when TCGplayer priced it (so copies priced by PriceCharting+TCGplayer
    and by TCGplayer alone count as one card), else the value card's id."""
    c, g = val[0], val[1]
    return (c.get("tcg") or c.get("id") or c["label"], g)


def several_cards(cs):
    """True when a title matched different Pokemon at different numbers ("Groudon 184/XY-P Kyogre 177/XY-P"): a set of cards."""
    seen = {}
    for c in cs:
        seen.setdefault(str(c.get("num")), []).append({w for w in c["words"] if len(w) > 2})
    groups = [set.union(*v) for v in seen.values()]
    return any(a and b and not (a & b) for i, a in enumerate(groups) for b in groups[i + 1:])


BAD_COND = {}      # listing id -> the played condition its eBay page gives


def names_in(words, tl):
    """Every name word is in the title. A one-letter name (the Supporter N) must stand alone, or it matches any title with that letter."""
    return all(re.search(rf"(?<![a-z0-9']){re.escape(w)}(?![a-z0-9'])", tl) if len(w) == 1 else w in tl for w in words)


# (end of the PriceCharting address, artist who tells the pair apart, True for the dearer card)
TWIN_ART = [("/kadabra-series-iii-64", "tanaka", True), ("/kadabra-series-iii-yoshida-64", "tanaka", False)]


class Values:
    def __init__(self, cards):
        self.by = {}
        for c in cards:
            self.by.setdefault(c["num"], []).append(c)

    @staticmethod
    def nums(title):
        t = title.replace(" / ", "/")
        out = set()
        for a, b in re.findall(r"\b(\d{1,3}a?)/(\d{2,3})\b", t):
            out.add(f"{a.lstrip('0') or '0'}/{b.lstrip('0')}")
        for a, b in re.findall(r"\b(\d{3})/([A-Z]{1,4}-?P)\b", t, re.I):
            out.add(f"{int(a)}/{b.upper()}")
        if lang_of(title) == "JP":
            for n in re.findall(r"(?:#|\bno\.?\s*)0*(\d{1,3})\b", t, re.I):
                out.add(f"No.{int(n)}")
            # bare Pokedex number ("Houndoom Holo 229 Neo 2"), only when the title has no other card number:
            # 3 digits, not part of 12/34, 9.5, a year or "pop 441"
            for n in [] if out else re.findall(r"(?<![/\d.])(?<!pop )(?<!pop: )\b(\d{3})\b(?![/\d.])", t, re.I):
                out.add(f"No.{int(n)}")
        return out

    @staticmethod
    def _fits_set(title, c):
        """Japanese vintage cards are numbered by Pokédex number (No.229), so the same number is in several sets.
        False when such a title names one of those sets but not the value card's set (Neo Discovery vs Neo Revelation,
        Erika's Ivysaur Gym Challenge vs Base Set Ivysaur). Cards numbered 4/102 etc. are left alone."""
        if not str(c.get("num", "")).startswith("No."):
            return True
        want = set_of(c["label"])
        t = neo_n(norm(title)) + " "
        named = {code for name, code in SETS + NEO_N if name in t and code in POKEDEX_SETS}
        return not (want and named and want not in named)

    @staticmethod
    def _same_set(title, c):
        """Japanese titles that name a set must match the value card's set: "CP5 Mythical & Legendary 001/036" Celebi is
        not the Awakening Legends (Neo 3) Celebi that also got filed under 1/36. English cards are told apart by x/102 totals."""
        if c.get("lang") != "JP":
            return True
        a, b = set_of(title), set_of(c["label"])
        return not (a and b and a != b)

    @staticmethod
    def _same_art(tl, c):
        """Two different cards with the same name, number and set, told apart only by artist (Vending Series 3 Kadabra
        No.064: Miki Tanaka's sells for about twice Shin-ichi Yoshida's). The dearer one's price is used only when the
        title names its artist; a title that names nobody gets the cheaper one's."""
        for path, artist, dearer in TWIN_ART:
            if (c.get("pc") or "").endswith(path):
                return (artist in tl) == dearer
        return True

    @staticmethod
    def _score(tl, c):
        """How specifically the title names this card's set: longest matching key wins."""
        tl = neo_n(tl)
        return max([len(k) for k in c["keys"] if k in tl] or [0])

    def find_slab(self, title):
        """Slab-play entry for a raw copy in any condition: the card's low-grade and PSA 7 sale prices."""
        if REPRINT.search(title) or SLAB.search(re.sub(r"\b(psa|cgc|bgs)\s*\d*\s*(contender|candidate|worthy|ready|potential)\b", "", title, flags=re.I)):
            return None
        tl, lang = norm(title), lang_of(title)
        first, rev, sl = bool(FIRST.search(title)), bool(REV.search(title)), "shadowless" in tl
        best = []
        for n in self.nums(title):
            for c in self.by.get(n, []):
                if not c.get("slab") or c["lang"] != lang:
                    continue
                if c["keys"] and not any(k in neo_n(tl) for k in c["keys"]):
                    continue
                if not names_in(c["words"], tl) or c["first"] != first or c["rev"] != rev or c["sl"] != sl:
                    continue
                if pre_of(title) != pre_of(c["label"]):
                    continue
                if {m.lower() for m in ODD.findall(title)} != {m.lower() for m in ODD.findall(c["label"])}:
                    continue
                if bool(NOSYM.search(title)) != bool(NOSYM.search(c["label"])):
                    continue
                if not self._fits_set(title, c) or not self._same_set(title, c) or not self._same_art(tl, c):
                    continue
                best.append((self._score(tl, c), c))
        return max(best, key=lambda b: (b[0], b[1].get("checked") or "", b[1]["label"]))[1] if best else None

    def find(self, title, nm=False):
        title = fix_spelling(title)
        if REPRINT.search(title):
            return None
        g = grade_of(title)
        if not g and nm:
            g = "Raw"
        if not g or g == "graded?":
            return None
        eq = gem_eq(title, g)   # CGC Pristine / BGS 10 / Black Label / TAG 10: valued off the PSA 10 price
        rough = None if eq else rough_eq(g)
        if g in ("BGS 10", "TAG 10") and not eq:
            return None
        if eq:
            return self._find(title, (eq[0], "PSA 10", eq[1]))
        hit = None if g == "CGC 10" else self._find(title, (g, g, 1.0))   # that grader's own price when there is one
        return hit or (self._find(title, rough) if rough else None)

    def _find(self, title, how):
        label, gl, f = how
        tl, lang = norm(title), lang_of(title)
        first, rev, sl = bool(FIRST.search(title)), bool(REV.search(title)), "shadowless" in tl
        best = []
        for n in self.nums(title):
            for c in self.by.get(n, []):
                if c["lang"] != lang or gl not in c["g"]:
                    continue
                if c["keys"] and not any(k in neo_n(tl) for k in c["keys"]):
                    continue
                if not names_in(c["words"], tl):
                    continue
                if c["first"] != first or c["rev"] != rev or c["sl"] != sl:
                    continue
                if pre_of(title) != pre_of(c["label"]):
                    continue  # Dark / Light / Shining Houndoom are different cards from Houndoom
                if {m.lower() for m in ODD.findall(title)} != {m.lower() for m in ODD.findall(c["label"])}:
                    continue  # promo / premium file / vending / deck printings are different cards from the set card
                if bool(NOSYM.search(title)) != bool(NOSYM.search(c["label"])):
                    continue  # no-symbol / no-rarity printings are different cards (and values) from the normal one
                if re.search(r"\bgl\b", tl) and re.search(r"lv\.?\s*x", c["label"], re.I) and not re.search(r"lv\.?\s*x", tl):
                    continue  # Gengar GL 43/90 (Pt2) shares its number with Gengar LV.X 43/90 (Pt4), worth ten times more
                if not self._fits_set(title, c) or not self._same_set(title, c) or not self._same_art(tl, c):
                    continue  # same number, different set (Japanese No.229 Houndoom is in Neo 2 and Neo 3; CP5 vs Neo 3 1/36)
                best.append((self._score(tl, c), c))
        if not best:
            return None
        if several_cards([c for _, c in best]):
            return None       # two or three different cards in one listing: one card's value says nothing about it
        # the same card can be stored twice (No.103 and 103/128): the most recently checked price wins, the same one every run
        c = max(best, key=lambda b: (b[0], b[1].get("checked") or "", b[1]["label"], b[1].get("id") or ""))[1]
        if label != gl:
            nxt = c["g"].get("PSA 10")
            if gl != "PSA 10" and nxt and c["g"][gl] >= 0.6 * nxt:
                return None      # a lower grade priced close to (or over) the PSA 10 means a misfiled sale: no base for an estimate
            return c, f"{label} (valued at {f:.0%} of {gl})", int(round(c["g"][gl] * f))
        return c, gl, c["g"][gl]


# Other graders' top grades count as gem copies for buying slabs (grading plays stay PSA-only). No sold columns for
# them, so each is valued at a share of the card's PSA 10 price: Black Label 100%, BGS 10 90%, CGC Pristine 85%, TAG 70%.
# Below that (and for a plain CGC 10 Gem Mint) see rough_eq.
GEM_EQ_F = {"black": ("BGS Black Label 10", 1.0), "BGS 10": ("BGS 10", 0.9), "CGC 10": ("CGC Pristine 10", 0.85), "TAG 10": ("TAG 10", 0.7)}


def gem_eq(title, g):
    """(label, share of PSA 10) for a BGS 10 / Black Label / CGC Pristine 10 / TAG 10 slab, else None."""
    if g == "BGS 10":
        return GEM_EQ_F["black"] if re.search(r"black\s*label", title, re.I) else GEM_EQ_F["BGS 10"]
    if g == "CGC 10":
        return GEM_EQ_F["CGC 10"] if re.search(r"pristine", title, re.I) else None
    if g == "TAG 10":
        return GEM_EQ_F["TAG 10"]
    return None


# Celebrations (2021) and 30th Celebration (2026) Classic Collection reprints keep the original's name and number, and
# sellers often title the slab with the original set only. A slab like that with no original year or edition in the title,
# at under 60% of the original's value, gets no value.
CLASSIC = {"2/102": "blastoise", "4/102": "charizard", "15/102": "venusaur", "73/102": "oak", "15/82": "rocket", "8/82": "gyarados",
           "15/132": "zapdos", "20/111": "cleffa", "66/64": "magikarp", "9/95": "groudon", "93/101": "gardevoir", "17/17": "umbreon",
           "88/92": "mew", "15/106": "claydol", "109/111": "luxray", "145/147": "garchomp", "107/123": "donphan", "113/114": "reshiram",
           "114/114": "zekrom", "54/99": "mewtwo", "97/146": "xerneas", "76/108": "rayquaza", "60/145": "lele"}
try:
    for _r in json.load(open(P("tcg.json"), encoding="utf-8")).get("cards", []):
        if "30th Celebration Classic" in _r[2] and "/" in _r[0]:
            CLASSIC.setdefault("/".join(p.lstrip("0") for p in _r[0].split("/")), norm(_r[1]).split()[0])
except Exception:
    pass
ORIGINAL = re.compile(r"\b(199\d|200\d|201\d)\b|1st ed|first ed|shadowless|unlimited", re.I)


def classic_reprint(title, price, val):
    if not SLAB.search(title) or ORIGINAL.search(title) or lang_of(title) == "JP" or price >= 0.6 * val[2]:
        return False
    t = norm(title)
    return any(CLASSIC.get(f"{int(a)}/{int(b)}", "\0") in t for a, b in re.findall(r"\b(\d{1,3})\s*/\s*(\d{2,3})\b", title))


# Other companies' lower grades, valued at a cautious share of a PSA price. Checked against Dec 2026 sales of three vintage
# cards: CGC 9 and CGC 8 made about 60% of the same PSA grade, a CGC 10 Gem Mint about 80% of a PSA 9. BGS, SGC and TAG
# shares are cautious guesses. Half grades use the PSA grade below. ACE and small local graders are never valued this way.
def rough_eq(g):
    """(label, PSA column, share) for a CGC / BGS / SGC / TAG slab, else None."""
    m = re.match(r"(CGC|BGS|SGC|TAG) (10|9\.5|9|8\.5|8|7\.5|7)$", g or "")
    if not m:
        return None
    co, n = m.groups()
    if n == "10":
        return (f"{co} 10 Gem Mint", "PSA 9", 0.8) if co == "CGC" else ("SGC 10", "PSA 9", 0.8) if co == "SGC" else None
    if n == "9.5":
        return g, "PSA 9", {"CGC": 0.7, "BGS": 1.0, "SGC": 0.7, "TAG": 0.7}[co]
    return g, f"PSA {int(float(n))}", 0.7 if co == "BGS" else 0.6


def base_g(g):
    """The value column a grade label was read from ('PSA 10' for the other graders' gem grades)."""
    m = re.search(r"of (PSA \d+)\)", g or "")
    return m.group(1) if m else g


# corrections.txt: your own condition calls on listings the title gets wrong. One per line:
#   <eBay item number or listing URL>  <code>  # note
# codes: lp / ex (kept as played slab plays), mp / hp / dmg (damaged: hidden by default), grader (not the grader the title
# claims: hidden like other wrong-grader slabs), hide (never highlight). The call sticks for as long as the listing lives.
CORR_CODES = {"ex": "damage: excellent", "lp": "damage: lp", "mp": "damage: mp", "hp": "damage: hp", "dmg": "damage: damaged",
              "hide": "damage: hidden by you"}


def corrections():
    out = {}
    try:
        lines = open(P("corrections.txt"), encoding="utf-8").read().splitlines()
    except OSError:
        return out
    for l in lines:
        body, _, note = l.partition("#")
        parts = body.split()
        if len(parts) < 2:
            continue
        m = re.search(r"(\d{9,15})", parts[0])
        code = parts[1].lower()
        if not m:
            continue
        if code.startswith("grader"):
            out[m.group(1)] = "grader: " + (note.strip() or "not the grader in the title")[:40] + " (your call)"
        elif code in CORR_CODES:
            out[m.group(1)] = CORR_CODES[code]
    return out



# ---------------------------------------------------------------- modern SIR/SAR bulk
BULK_COUNT = [
    re.compile(r"(?<![\d/#.])(\d{1,3})\s?(?:x\s?)?(?:pok[eé]mon\s|japanese\s|english\s|jp\s|en\s|card\s|mixed\s|assorted\s|different\s)*"
               r"(?:sirs?|sars?|s\.i\.r|special illustration|special art|irs?|ars?|illustration rare|art rare|cards|pcs|pieces)\b", re.I),
    re.compile(r"(?:\bx|×)\s?(\d{1,3})\b", re.I),
    re.compile(r"(?<![\d/#.])\b(\d{1,3})\s?(?:x|×)(?:\s|$)", re.I),
    re.compile(r"\b(?:lot|set|bundle|collection) of (\d{1,3})\b", re.I),
    re.compile(r"(\d{1,3})\s?枚"),
]


BULK_RARE_COUNT = re.compile(r"(?<![\d/#.])(\d{1,3})\s?(?:x\s?)?(?:pok[eé]mon\s|japanese\s|english\s|jp\s|en\s|mixed\s|different\s)*"
                             r"(?:sirs?|sars?|s\.i\.r|special illustration|special art|irs?|ars?|illustration rares?|art rares?)\b", re.I)
# a bundle padded with other cards: its card count isn't a count of SIR/SAR/IR/AR cards
BULK_FILLER = re.compile(r"\bcommons?\b|uncommons?|\bbulk (cards|commons)|energ(y|ies)\b|reverse holos?|"
                         r"\+\s?\d+\s?(other|more|random|bonus|cards)|\bbonus\b|random cards|\bnon[- ]?holos?\b", re.I)
BULK_CHASE = re.compile(r"\b(charizard|pikachu|umbreon|espeon|eevee|sylveon|vaporeon|jolteon|flareon|leafeon|glaceon|gengar|mew|"
                        r"mewtwo|lugia|rayquaza|gardevoir|greninja|lillie|iono|n's|marnie|erika|misty|cynthia|giratina|dragonite|"
                        r"snorlax|blastoise|venusaur|gyarados|ho-oh|suicune|tyranitar|milotic|lucario|zoroark|celebi|jirachi)\b", re.I)


# the count covers lesser cards too: other rarities named beside SAR/AR, one card number for the whole lot, "incl.", evolution-line sets
BULK_MIX = re.compile(r"\b(sr|rr|rrr|rrk|ur|hr|rh|chr|csr|ssr|ma|ace|ace spec|vmax|vstar|v|gx)\b|ultra rare|mega bulk|\bincl?\b|including|collection bundle|master ?ball", re.I)


def bulk_mixed(title, n):
    return bool(BULK_MIX.search(title) or (n or 0) > 3 and re.search(r"\b\d{3}\s?/\s?\d{3}\b", title))


def bulk_count(title):
    """(cards the title says the bundle has, True if that count is of SIR/SAR/IR/AR cards) or (None, False).
    151 (the set) and card numbers don't count."""
    for rare_only, rxs in ((True, [BULK_RARE_COUNT]), (False, BULK_COUNT)):
        for rx in rxs:
            for m in rx.finditer(title):
                n = int(m.group(1))
                if n == 151 and re.search(r"\b151\b", title) and not re.search(r"151\s?(cards|pcs)", title, re.I):
                    continue
                if 2 <= n <= 500:
                    return n, rare_only
    return None, False


def bulk_chase(title):
    """Chase Pokemon / trainers named in a bundle title (they sell first at a show)."""
    return sorted({m.group(1).lower() for m in BULK_CHASE.finditer(title)})


def bulk_tier(title):
    """SIR/SAR (special), IR/AR, or both in one bundle."""
    sp = bool(re.search(r"\b(sirs?|sars?|s\.i\.r)\b|special illustration|special art|ＳＡＲ|スペシャルアート", title, re.I))
    ir = bool(re.search(r"\b(irs?|ars?)\b|(?<!special )illustration rare|(?<!special )art rare|ＡＲ", title, re.I))
    return "mixed" if sp and ir else "SIR/SAR" if sp else "IR/AR"


def bulk_lang(title, country):
    if re.search(r"chinese|s-chinese|t-chinese|simplified|traditional|中文|简体|繁體|\bcn\b|\bchn\b", title, re.I):
        return "CN"
    if re.search(r"korean|한국|\bkr\b|\bkor\b", title, re.I):
        return "KR"
    if re.search(r"\bthai\b|indonesian|\bindo\b", title, re.I):
        return "other"
    if re.search(r"japan|\bjpn?\b|日本|まとめ|ＳＡＲ|ＡＲ|\bs?ars?\b|special art|(?<!special )art rare", title, re.I):
        return "JP"
    if re.search(r"english|\beng?\b|\bs?irs?\b|illustration rare|special illustration", title, re.I):
        return "EN"
    return "JP" if country == "JP" else "?"

# ---------------------------------------------------------------- gem-rate targets matched straight from titles
# The weekly gem-rate list (gemrates.json) covers cards that aren't in values.json, so listings are also matched to it
# by card number and set size ("30/165", "H24/H32", "RC21"), the card's name and its variant (reverse, shadowless, 1st...).
# Set sizes and words: the same table gems.html uses for its eBay searches.
GEM_SETS = {"base-set": [102, "base"], "jungle": [64, "jungle"], "fossil": [62, "fossil"], "team-rocket": [82, "rocket"], "gym-heroes": [132, "heroes"], "gym-challenge": [132, "challenge"], "neo-genesis": [111, "genesis"], "neo-discovery": [75, "discovery"], "neo-revelation": [64, "revelation"], "neo-destiny": [105, "destiny"], "legendary-collection": [110, "legendary"], "expedition": [165, "expedition"], "aquapolis": [147, "aquapolis"], "skyridge": [144, "skyridge"], "ruby-&-sapphire": [109, "sapphire"], "sandstorm": [100, "sandstorm"], "dragon": [97, ""], "team-magma-&-team-aqua": [95, "magma"], "hidden-legends": [101, "hidden"], "fire-red-&-leaf-green": [112, "firered"], "team-rocket-returns": [109, "returns"], "deoxys": [107, ""], "emerald": [106, "emerald"], "unseen-forces": [115, "unseen"], "delta-species": [113, "delta"], "legend-maker": [92, "maker"], "holon-phantoms": [110, "holon"], "crystal-guardians": [100, "guardians"], "dragon-frontiers": [101, "frontiers"], "power-keepers": [108, "keepers"], "diamond-&-pearl": [130, ""], "mysterious-treasures": [123, "mysterious"], "secret-wonders": [132, "wonders"], "great-encounters": [106, "encounters"], "majestic-dawn": [100, "majestic"], "legends-awakened": [146, "awakened"], "stormfront": [100, "stormfront"], "platinum": [127, ""], "rising-rivals": [111, "rivals"], "supreme-victors": [147, "victors"], "arceus": [99, ""], "heartgold-&-soulsilver": [123, "heartgold"], "unleashed": [95, "unleashed"], "undaunted": [90, "undaunted"], "triumphant": [102, "triumphant"], "call-of-legends": [95, "call"], "black-&-white": [114, ""], "emerging-powers": [98, "emerging"], "noble-victories": [101, "noble"], "next-destinies": [99, "destinies"], "dark-explorers": [108, "explorers"], "dragons-exalted": [124, "exalted"], "dragon-vault": [20, "vault"], "boundaries-crossed": [149, "boundaries"], "plasma-storm": [135, ""], "plasma-freeze": [116, ""], "plasma-blast": [101, ""], "legendary-treasures": [113, ""], "xy": [146, ""], "flashfire": [106, "flashfire"], "furious-fists": [111, "furious"], "phantom-forces": [119, "phantom"], "primal-clash": [160, "primal"], "roaring-skies": [108, "roaring"], "ancient-origins": [98, "ancient"], "breakthrough": [162, "breakthrough"], "breakpoint": [122, "breakpoint"], "generations": [83, "generations"], "fates-collide": [124, "fates"], "steam-siege": [114, "steam"], "evolutions": [108, "evolutions"]}
GEM_VARIANT = {"Reverse Holo": r"reverse|rev holo|\brh\b", "Shadowless": r"shadowless", "1st Edition": r"1st|first edition",
               "Toys R Us": r"toys|\btru\b", "Prerelease": r"prerelease|pre-release", "Prerelease Staff": r"staff",
               "No Symbol": NOSYM.pattern.lower(), "Gold Border": r"gold", "City Championships": r"championship", "Cosmos Holo": r"cosmos", "Destiny Deoxys": r"destiny"}
GEM_WOTC = re.compile(r"^(base-set|jungle|fossil|team-rocket$|gym-|neo-|legendary-collection)")
GEM_NOT_EN = re.compile(r"japanese|\bjpn?\b|korean|chinese|\bjapan\b|italian|german|french|spanish|portuguese", re.I)


REPRINT_SET = re.compile(r"classic collection|celebrations|trick or trade|mcdonald", re.I)
REPRINT_SET_T = re.compile(r"celebrations?|classic collection|25th|trick or trade|mcdonald", re.I)


def set_hit(gset, tl):
    """Does the listing title name this TCGplayer set? ('SM9: Tag Bolt' -> 'tag bolt'; 'Base Set 2' needs the 2)."""
    g = re.sub(r"^[a-z0-9-]+:\s*", "", gset.lower())
    g = re.sub(r"\(.*?\)", "", g).strip()
    return bool(g) and re.search(r"\b" + re.escape(g) + r"\b", tl.replace("'", "")) is not None


class TcgPrices:
    """TCGplayer market prices (tcg.json from tcg_prices.py) for raw Near Mint copies: a second opinion next to
    PriceCharting's NM raw price, and the only raw value for cards PriceCharting has none for."""
    GENERIC = set("holo rare card pokemon japanese promo full art the of ex gx".split())

    def __init__(self, data):
        self.date = (data.get("generated") or "")[:10]
        self.by = {}
        for num, name, gset, sub, usd, aud, lang, pid in data.get("cards", []):
            self.by.setdefault((lang, num.upper()), []).append((name, gset, sub, aud, pid))

    def find(self, title):
        """(A$ market, label, url) for a raw listing's card and printing, or None when unsure."""
        if not self.by:
            return None
        title = fix_spelling(title)
        if REPRINT.search(title):
            return None
        lang, tl = lang_of(title), norm(title)
        nums = Values.nums(title)
        nums |= {f"{a.upper()}{int(b)}" for a, b in re.findall(r"\b(SWSH|SM|XY|BW|HGSS|DP|SV)0*(\d{1,3})\b", title, re.I)}
        nums = {n for n in nums if not n.startswith("No.")}
        if len(nums) != 1:
            return None
        rows = self.by.get((lang, next(iter(nums)).upper()), [])
        first, rev, sl = bool(FIRST.search(title)), bool(REV.search(title)), "shadowless" in tl
        fits = []
        for name, gset, sub, aud, pid in rows:
            words = [w for w in re.findall(r"[a-z]{3,}", name.lower().replace("'", "")) if w not in self.GENERIC]
            if "lvx" in words:           # TCGplayer writes "Palkia LVX"; sellers write LV.X, Lv X or LvX
                if not re.search(r"\blv\.?\s*x\b", title, re.I):
                    continue
                words.remove("lvx")
            if not words or not all(w in tl.replace("'", "") for w in words):
                continue
            s_ = sub.lower()
            if ("reverse" in s_) != rev or ("1st" in s_) != first or ("shadowless" in gset.lower()) != sl:
                continue
            fits.append((len(words), name, gset, sub, aud, pid))
        if not fits:
            return None
        if not REPRINT_SET_T.search(title):   # Celebrations Classic Collection reuses 4/102, 15/102...
            fits = [f for f in fits if not REPRINT_SET.search(f[2])] or []
        if not fits:
            return None
        top = max(f[0] for f in fits)
        best = {(f[2], f[3]): f for f in fits if f[0] == top}
        if len({f[2] for f in best.values()}) > 1:
            # same name and number in two sets: keep the set the title names, else give up
            named = {k: f for k, f in best.items() if set_hit(f[2], tl)}
            if len({f[2] for f in named.values()}) != 1:
                return None
            best = named
        f = min(best.values(), key=lambda f: f[4])   # Holofoil vs Normal etc.: take the cheaper (conservative)
        return f[4], f"{f[1]} ({f[2]}{', ' + f[3] if f[3] else ''})", f"https://www.tcgplayer.com/product/{f[5]}"


TCG_ONLY = 0.65   # measured 1 Jan 2027 on 187 cards from 2003 on or Japanese with both prices: about three in four sell above 65% of TCGplayer's price


def with_tcg(val, title, nm, T):
    """Raw NM value with TCGplayer as the second opinion: the lower of PriceCharting and TCGplayer, or TCGplayer alone."""
    if not nm or (val and val[1] != "Raw") or grade_of(title) not in ("", "Raw"):
        return val
    t = T.find(title)
    if not t:
        return val
    aud, label, url = t
    if val:
        c, g, v = val
        if max(aud, v) > 2 * min(aud, v):
            c = dict(c, split=max(aud, v))        # the two sources disagree by more than half: say so
        if aud < v:
            return dict(c, src=f"TCGplayer market {T.date}, under PriceCharting's A${v:,} ({c.get('src', '')})", tcg=url), g, aud
        return dict(c, src=f"{c.get('src', '')}; TCGplayer market A${aud:,}", tcg=url), g, v
    return {"id": "tcg:" + url.rsplit("/", 1)[-1], "label": label, "g": {"Raw": aud}, "thin": [],
            "src": f"TCGplayer market price {T.date} (no PriceCharting value)", "tcg": url}, "Raw", aud


class GemMatcher:
    def __init__(self, targets):
        self.idx = {}
        for path, t in targets.items():
            slug = (t.get("set") or "").replace("pokemon-", "")
            total = (GEM_SETS.get(slug) or [None])[0]
            name = (t.get("name") or "").split("   ")[0]
            variants = re.findall(r"\[([^\]]+)\]", name)
            plain = re.sub(r"\[[^\]]*\]|#\S+", " ", name).strip()
            num = str(t.get("num") or "").lower()
            if re.fullmatch(r"\d+", num):
                if not total:
                    continue
                key = f"{int(num)}/{total}"
            elif re.fullmatch(r"[a-z]{1,3}\d+", num):
                key = re.sub(r"([a-z]+)0*(\d+)", r"\1\2", num)
            else:
                continue
            words = [w.lower() for w in re.findall(r"[A-Za-z']+", plain) if len(w) >= 2 and w != "M"]
            mega = plain.startswith("M ")
            self.idx.setdefault(key, []).append((path, words, mega, variants, bool(GEM_WOTC.match(slug))))

    def find(self, title):
        """PriceCharting path of the gem-rate target this English title is, or None (none or more than one fit)."""
        tl = title.lower()
        if GEM_NOT_EN.search(tl):
            return None
        keys = {f"{int(a)}/{int(b)}" for a, b in re.findall(r"(?<![\d/])0*(\d{1,3})\s*/\s*0*(\d{2,3})(?!\d)", tl)}
        keys |= {f"{a}{int(n)}" for a, n in re.findall(r"\b(h|sh|rc|sl|sv)\s?0*(\d{1,2})(?:\s*/\s*(?:h|sh|rc|sl|sv)?\s?\d{1,3})?\b", tl)}
        hits = []
        for k in keys:
            for path, words, mega, variants, wotc in self.idx.get(k, []):
                if not all(re.search(r"\b" + re.escape(w) + r"\b", tl) for w in words):
                    continue
                if mega and not re.search(r"\bm\b|mega", tl):
                    continue
                if any(not re.search(GEM_VARIANT[v], tl) for v in variants if v in GEM_VARIANT):
                    continue
                if "Reverse Holo" not in variants and re.search(GEM_VARIANT["Reverse Holo"], tl):
                    continue
                if wotc and "1st Edition" not in variants and re.search(GEM_VARIANT["1st Edition"], tl):
                    continue
                if wotc and "Shadowless" not in variants and re.search("shadowless", tl):
                    continue
                if "No Symbol" not in variants and NOSYM.search(tl):
                    continue      # and the error card isn't the ordinary one
                hits.append(path)
        hits = list(dict.fromkeys(hits))
        return hits[0] if len(hits) == 1 else None


# ---------------------------------------------------------------- main
def main():
    L = load("listings.json", {"items": []})
    S = load("stores.json", {"items": []})
    V = Values(load("values.json", {"cards": []}).get("cards", []))
    T = TcgPrices(load("tcg.json", {}))
    # gem-rate targets from gemrates.py (weekly): PriceCharting card path -> kind (SAFE / HUNT), max raw price, gem rate
    GEM = load("gemrates.json", {}).get("targets") or {}
    GM = GemMatcher(GEM)
    SHOP_PHOTOS = {s.get("shop"): s.get("photos") for s in S.get("shops", []) if s.get("photos")}
    H = load("history.json", {"ids": {}})
    today = day_of(L.get("generated"))
    cutoff = (datetime.fromisoformat(today) - timedelta(days=KEEP_DAYS)).date().isoformat()

    qcat = categories(P("queries.txt"))
    cat_of_q = dict(qcat)
    cats = [GRADE_CAT, SLAB_CAT, CRACK_CAT] + [c for c in dict.fromkeys(c for _, c in qcat) if c not in (SLAB_CAT, GRADE_CAT, CRACK_CAT)]
    want_cat = {c: any(q.startswith("+") for q, cc in qcat if cc == c) for c in cats}
    want_cat[SLAB_CAT] = want_cat[GRADE_CAT] = want_cat[CRACK_CAT] = True
    shop_seen = ""
    try:
        shop_seen = datetime.fromisoformat(str(S.get("generated")).replace("Z", "+00:00")).astimezone(SYD).strftime("%-d %b %-I:%M%p").replace("AM", "am").replace("PM", "pm")
    except Exception:
        pass
    qm = QueryMatcher([q for q, _ in qcat if "@pawn" not in q and "@trusted" not in q and "@sealed" not in q])  # seller-only lines match any title
    pawn_set = {str(n).lower() for n in L.get("pawn_sellers", [])}
    try:
        trusted_set = {l.split("#")[0].strip().lower() for l in open(P("trusted_sellers.txt"), encoding="utf-8")} - {""}
    except Exception:
        trusted_set = set()

    items = [dict(x, shop=0) for x in L.get("items", [])] + [dict(x, shop=1) for x in S.get("items", []) if x.get("available", True)]
    # sellers who list graded 10s grade their own copies, so their raw cards have likely been picked over (pawn shops excepted:
    # they buy slabs in). Same rule as build_feed.py's tenSellers; pushes them down the gem-buy and grade-play lists.
    tens_set = {str(x.get("seller") or "").lower() for x in items if x.get("seller") and TEN_RX.search(x.get("title") or "")
                and not PAWN_NAME.search(str(x.get("seller"))) and str(x.get("seller")).lower() not in pawn_set}
    CORR = corrections()
    for x in items:
        m = re.search(r"(\d{9,15})", str(x.get("id") or "")) or re.search(r"/itm/(?:[^/]*/)?(\d{9,15})", str(x.get("url") or ""))
        if m and m.group(1) in CORR:
            x["flag"], x["nm"] = CORR[m.group(1)], 0      # your condition call beats the title's
        elif not x.get("flag") and feedlib.unproven(x):
            x["flag"] = "slab?"      # says PSA etc., listed as not graded: no value, no highlights
    # photocheck.py read the listing's photo: a cheaper version than the title claims is hidden and never a deal
    PHOTO = load("photocheck.json", {}).get("items") or {}
    for x in items:
        r_ = PHOTO.get(str(x.get("id")))
        if r_ and r_.get("v") == "cheaper" and not x.get("flag"):
            num = re.search(r"\S*\d\S*$", r_.get("shows") or "")
            x["flag"], x["nm"] = ("damage: photo shows " + ("reprint " if re.search("classic collection|celebration", r_.get("set") or "", re.I) else "")
                                  + (num.group(0) if num else "another card"))[:40], 0
    # nosym.py looked for the set symbol in photos of Jungle holos: a "no symbol" title whose photo shows one is an ordinary card
    NOSY = load("nosym.json", {}).get("items") or {}
    for x in items:
        if (NOSY.get(str(x.get("id"))) or {}).get("v") == "symbol" and NOSYM.search(x.get("title", "")) and not x.get("flag"):
            x["flag"], x["nm"] = "damage: photo shows the set symbol", 0
    # bestbuys.py read these listings' eBay pages: played whatever the title says
    for i_, c_ in load("best_check.json", {}).items():
        if c_.get("bad"):
            BAD_COND[i_] = c_.get("cc") or "played"
    for x in items:
        if not x.get("flag") and str(x.get("id")) in BAD_COND:
            x["flag"], x["nm"] = ("damage: " + BAD_COND[str(x["id"])].lower())[:40], 0
    ids = H.get("ids", {})
    had_before = any(r.get("f", today) < today for r in ids.values())

    # 1. update history
    by_hash = {}
    for i, r in ids.items():
        if r.get("l", "") < today and r.get("h"):
            by_hash.setdefault(r["h"], i)
    cur = {}
    for x in items:
        i = str(x.get("id"))
        p = land_aud(x)
        if not p:
            continue
        k = None if x.get("lot") else card_key(key_title(x.get("title", "")))   # lots aren't one card
        auc = 1 if "AUCTION" in (x.get("options") or []) else 0
        h = hashlib.md5((str(x.get("seller")) + "|" + norm(x.get("title", ""))).encode()).hexdigest()[:10]
        r = ids.get(i)
        if r is None:
            r = {"f": today, "l": today, "p0": p, "pm": p, "p": p, "pp": None, "k": k, "h": h, "a": auc, "v": 1 if x.get("var") else 0}
            old = by_hash.get(h)
            if old and old != i:
                r["re"] = ids[old].get("f")      # relisted: same seller and title seen before under another listing
                r["p0"] = ids[old].get("p0", p) if not (auc or ids[old].get("a")) else p
            ids[i] = r
        else:
            if r.get("l") != today:
                r["pp"] = r.get("p")              # yesterday's (or the last seen day's) price
            if auc or r.get("a"):
                r["pp"] = None                    # auction bids aren't price drops
            if x.get("var"):
                r["pp"] = None                    # multi-option listings: the price may be a different option each day
            r["l"], r["p"], r["k"], r["a"], r["v"] = today, p, k, auc, 1 if x.get("var") else 0
            r["pm"] = min(r.get("pm") or p, p)
        cur[i] = x
    for i in [i for i, r in ids.items() if r.get("l", "") < cutoff]:
        del ids[i]

    # lowest price per card over the last 30 days (all listings seen, including ended ones)
    low, seen_n = {}, {}
    for i, r in ids.items():
        k = r.get("k")
        if k:
            if not r.get("a") and not r.get("v"):  # auction bids (often A$1-10 starts) and multi-option prices aren't asking prices
                low[k] = min(low.get(k, 1e12), r.get("pm") or 1e12)
            seen_n[k] = seen_n.get(k, 0) + 1
    live_n = {}
    for i in cur:
        k = ids[i].get("k")
        if k:
            live_n[k] = live_n.get(k, 0) + 1

    # 1b. card values for every live listing, and values that look wrong
    # (many live copies far "under" a value usually means the value or the match is off, not that they're all bargains)
    gen = L.get("generated")
    try:
        now = datetime.fromisoformat(str(gen).replace("Z", "+00:00"))
    except Exception:
        now = datetime.now(timezone.utc)
    vals, groups = {}, {}
    for i, x in cur.items():
        val = None if x.get("lot") or x.get("flag") == "slab?" else with_tcg(V.find(x.get("title", ""), x.get("nm") == 1), x.get("title", ""),
                                                    x.get("nm") == 1, T)
        if val and classic_reprint(x.get("title", ""), ids[i]["p"], val):
            val = None       # number and name were reprinted in a Classic Collection and it costs far less than the original
        vals[i] = val
        if val and "AUCTION" not in (x.get("options") or []) and x.get("country") not in SKIP_CC and not x.get("flag"):
            groups.setdefault(vkey(val), []).append(
                (landed_aud(x, ids[i]["p"]) / val[2], str(x.get("seller") or ""), i))
    for i, x in cur.items():  # sealed ETBs / boxes are judged against RRP, not a card value
        if sealed_kind(x):
            vals[i] = rrp_value(x)
    suspect = {}
    for (vid, g), rs in groups.items():
        under = [r for r in rs if r[0] <= 0.85]
        med = sorted(r[0] for r in rs)[len(rs) // 2]
        if len(under) >= SUSPECT_MIN and med <= SUSPECT_MED:
            c = vals[rs[0][2]][0]
            suspect[(vid, g)] = {"label": c["label"], "grade": g, "value": vals[rs[0][2]][2], "copies": len(rs), "under": len(under),
                                 "sellers": len({r[1] for r in rs}), "median_ratio": round(med, 2), "src": c.get("src", ""),
                                 "pc": c.get("pc", ""), "id": vid}

    # 1c. asking prices of the card's other live copies (landed, Buy It Now only): the second opinion when sold data is thin.
    # Compared with the next-cheapest copy from another seller rather than the average, since overpriced listings
    # drag averages up and make ordinary prices look like bargains.
    asks = {}
    for i, x in cur.items():
        k = ids[i].get("k")
        if (k and "AUCTION" not in (x.get("options") or []) and not x.get("flag") and not x.get("var")
                and x.get("country") not in SKIP_CC):
            asks.setdefault(k, []).append((landed_aud(x, ids[i]["p"]), i, str(x.get("seller") or "").lower()))

    def ask_of(i, k, seller):
        """{"med", "n", "sellers", "next"} for the card's other sellers' live copies, or None when fewer than ASK_MIN sellers."""
        seller = str(seller or "").lower()
        best = {}
        for p, j, s_ in asks.get(k, []):
            if j != i and s_ != seller and p > 0:
                best[s_] = min(best.get(s_, 1e12), p)   # one price per seller: their cheapest copy
        ps = sorted(best.values())
        if len(ps) < ASK_MIN:
            return None
        n = len(ps)
        med = ps[n // 2] if n % 2 else (ps[n // 2 - 1] + ps[n // 2]) / 2
        return {"med": med, "n": n, "next": ps[0]}

    # 2. per-listing extras + categories
    X, digest = {}, {c: {"cat": c, "want": want_cat[c], "total": 0, "new": 0, "drops": 0, "relisted": 0, "under": 0, "hi": []} for c in cats}
    BULK = []       # modern SIR/SAR bundles, for bulk.html and the summary
    JP_STOCK = []   # Hareruya 2 / Card Rush rows with their value check, for jpshops.html (6 Dec 2026)
    NOSY_FOUND = []  # Jungle holos with no set symbol in the photo and no mention of it in the title (nosym.py)
    GEM_LIVE = {}   # gem-rate target path -> its live Near Mint raw copies (for gems.html "Buy now" and the summary)
    digest["Other"] = {"cat": "Not in a category", "want": False, "total": 0, "new": 0, "drops": 0, "relisted": 0, "under": 0, "hi": []}
    for i, x in cur.items():
        t = x.get("title", "")
        r = ids[i]
        cs = list(dict.fromkeys(([cat_of_q[x["query"]]] if x.get("query") in cat_of_q else []) + [cat_of_q[q] for q in qm.matches(t)]))
        if PAWN_CAT in cats and str(x.get("seller") or "").lower() in pawn_set:
            cs = list(dict.fromkeys(cs + [PAWN_CAT]))   # anything a pawn shop lists, whichever search found it
        if TRUSTED_CAT in cats and str(x.get("seller") or "").lower() in trusted_set:
            cs = list(dict.fromkeys(cs + [TRUSTED_CAT]))
        if SEALED_CAT in cats and sealed_kind(x):
            cs = list(dict.fromkeys([SEALED_CAT] + cs))
        if x.get("bulk") and BULK_CAT in cats:
            cs = [BULK_CAT]                  # SIR/SAR bundles have their own category
        elif x.get("lot") and LOTS_CAT in cats:
            cs = [LOTS_CAT]                  # binders and lots stay in their own category ...
        elif LOTS_CAT in cs:
            cs = [c for c in cs if c != LOTS_CAT]   # ... and single cards never go in it
        auc = "AUCTION" in (x.get("options") or [])
        val = vals.get(i)
        p = r["p"]
        pl = landed_aud(x, p)        # with GST on overseas items: what it really costs delivered
        new = had_before and r["f"] == today and not r.get("re")
        drop = r.get("pp") and p <= r["pp"] * 0.95 and r["pp"] - p >= 2
        k = r.get("k")
        lowest = bool(k and not auc and seen_n.get(k, 0) >= 3 and p <= low.get(k, 0) + 0.01)
        ratio = round(pl / val[2], 3) if val else None
        sus = suspect.get(vkey(val)) if val else None
        if x.get("shop") and RANKED_SHOP.search(str(x.get("seller") or "")):
            # Hareruya 2 / Card Rush stock for jpshops.html: already condition A (raw) or graded, with its value check
            g_ = GEM.get(val[0].get("pc")) if val and val[0].get("pc") else None
            JP_STOCK.append({"t": t[:120], "pl": round(pl), "url": x.get("url") or "", "shop": x.get("seller") or "",
                             "g": val[1] if val else ("Raw" if x.get("nm") == 1 else ""), "v": round(val[2]) if val else None,
                             "r": ratio, "thin": bool(val and base_g(val[1]) in (val[0].get("thin") or [])),
                             "sus": bool(sus), "max_raw": g_.get("max_raw") if g_ else None, "new": 1 if new else 0,
                             "drop": 1 if drop else 0})
        hours = None
        if auc and x.get("ends"):
            try:
                hours = (datetime.fromisoformat(str(x["ends"]).replace("Z", "+00:00")) - now).total_seconds() / 3600
            except Exception:
                hours = None
        slab, slab_why = None, ""
        flag = str(x.get("flag") or "")
        if not auc and x.get("country") not in SKIP_CC and not flag.startswith(("reprint", "grader", "slab?")):
            slab = V.find_slab(t)
            if slab:
                sv = slab["slab"]
                floor = sv["low"] * SELL_KEEP - GRADE_COST - p      # if it comes back a low grade
                at7 = sv["mid"] * SELL_KEEP - GRADE_COST - p        # if it comes back a PSA 7
                if at7 >= 100 and floor >= -30:
                    slab_why = (f"slab play: low grade ({sv['lowg']}) ~A${sv['low']:,} → {'+' if floor >= 0 else '−'}A${abs(floor):,.0f}; "
                                f"PSA 7 ~A${sv['mid']:,} → +A${at7:,.0f} after grading and fees ({sv['src']})")
                    cs = [SLAB_CAT] + [c for c in cs if c != SLAB_CAT]
                else:
                    slab = None
        # slab play for any valued card: an Excellent or Lightly Played raw copy, judged at the grade that condition
        # usually gets (Excellent PSA 6, Lightly Played PSA 5); it has to pay at that grade and lose little one grade lower.
        # Moderately / heavily played and damaged copies stay out (only the slab-play want-list cards above take those).
        if (not slab and not auc and x.get("country") not in SKIP_CC | {"CN"} and not x.get("var") and not x.get("lot")
                and not SLAB.search(t) and not OTHER_SLAB.search(t) and not flag.startswith(("reprint", "grader", "slab?"))):
            cond = played_grade(t, flag, x.get("cardCondition"))
            if cond:
                pv = V.find(t, True)
                if pv and pv[1] == "Raw" and pv[0].get("src", "").startswith("PriceCharting"):
                    gv = pv[0]["g"]
                    want_g, low_g, label = cond
                    pw, plow = gv.get(want_g), gv.get(low_g)
                    if pw:
                        net = pw * SELL_KEEP - GRADE_COST - pl
                        net_low = plow * SELL_KEEP - GRADE_COST - pl if plow else None
                        if net >= max(GRADE_MIN_NET, GRADE_MIN_SHARE * pl) and (net_low is None or net_low >= -GRADE_MAX_LOSS * pl):
                            slab = {"slab": {}}
                            thin = [g for g in (low_g, want_g) if g in (pv[0].get("thin") or [])]
                            slab_why = (f"slab play ({label}, judged at {want_g}): A${pl:,.0f} landed{gst_of(pl, p)} → {want_g} ~A${pw:,} = "
                                        f"+A${net:,.0f} after A${GRADE_COST} grading and fees"
                                        + (f"; {low_g} ~A${plow:,} = {'+' if net_low >= 0 else '−'}A${abs(net_low):,.0f}" if net_low is not None else "")
                                        + (f"; PSA 7 ~A${gv['PSA 7']:,}" if gv.get("PSA 7") else "")
                                        + (" (low-grade prices are PriceCharting averages with few sales)" if thin else "")
                                        + f" — {pv[0]['label']}. Check the photos: the condition is the seller's word")
                            at7, floor = net, (net_low if net_low is not None else net)
                            cs = [SLAB_CAT] + [c for c in cs if c != SLAB_CAT]
        # crack play: an Australian-graded slab (CGA, OCE, TGA, Game Addict) valued as the raw NM card inside. Flagged when it
        # costs 20%+ under that raw value (any price up to raw if the slab says 9+), or when cracking it and sending it to PSA pays
        # at a PSA 7 without a big loss at PSA 6 (slabs labelled 9+: at a PSA 8, PSA 7 downside).
        crack, crack_why, crack_net = False, "", 0
        if (AU_GRADER.search(t) and not auc and x.get("country") not in SKIP_CC and not x.get("lot")
                and not SLAB.search(t) and not flag.startswith(("reprint", "grader", "damage"))):
            t_raw = re.sub(r"\s+", " ", AU_GRADE_WORDS.sub(" ", t)).strip() + " near mint"
            cv = V.find(t_raw, True)
            if cv and cv[1] == "Raw" and cv[2]:
                gv, raw = cv[0]["g"], cv[2]
                p7, p6, p8 = gv.get("PSA 7"), gv.get("PSA 6"), gv.get("PSA 8")
                n7 = p7 * SELL_KEEP - GRADE_COST - pl if p7 else None
                n6 = p6 * SELL_KEEP - GRADE_COST - pl if p6 else None
                n8 = p8 * SELL_KEEP - GRADE_COST - pl if p8 else None
                gm = AU_SLAB_GRADE.search(t)
                hi9 = bool(gm and float(gm.group(1) or gm.group(2)) >= 9)
                # labelled 9+: flagged up to the raw value, and judged at PSA 8 with PSA 7 as the downside (else PSA 7, PSA 6 downside)
                under = pl <= (CRACK_UNDER_HI if hi9 else CRACK_UNDER) * raw
                up, down = (n8, n7) if hi9 else (n7, n6)
                pays7 = up is not None and up >= max(GRADE_MIN_NET, GRADE_MIN_SHARE * pl) and (down is None or down >= -GRADE_MAX_LOSS * pl)
                if under or pays7:
                    crack, crack_net = True, max((n8 if hi9 else n7) or 0, raw * AU_RESALE - pl)
                    gr = AU_GRADER.search(t).group(1).upper()
                    sg = lambda v: ("+" if v >= 0 else "−") + f"A${abs(v):,.0f}"
                    glab = (" " + (gm.group(1) or gm.group(2))) if gm else ""
                    crack_why = (f"crack play ({gr}{glab} slab, valued as the raw card{'; labelled 9+, judged at PSA 8' if hi9 else ''}): A${pl:,.0f} landed{gst_of(pl, p)} vs raw NM ~A${raw:,}"
                                 + (f" ({round((1 - pl / raw) * 100)}% under)" if pl < raw else "")
                                 + (f"; cracked and sent to PSA: PSA 7 ~A${p7:,} = {sg(n7)}" if p7 else "")
                                 + (f", PSA 8 ~A${p8:,} = {sg(n8)}" if p8 else "")
                                 + (f", PSA 6 = {sg(n6)}" if n6 is not None else "")
                                 + f" after A${GRADE_COST} grading and fees — {cv[0]['label']}. Check the photos: the slab grade isn't a PSA grade")
                    cs = [CRACK_CAT] + [c for c in cs if c != CRACK_CAT]
        # grade play: Near Mint raw copy that pays after grading at the grade it's likely to get (PSA 8 for WotC/e-Card-era
        # and old Japanese cards, PSA 9 for later ones), without a big loss one grade lower
        gp, gp_why, gp_net = False, "", 0
        stock = stock_photos(x, SHOP_PHOTOS)
        who = seller_type(x, pawn_set)
        nm_ok = nm_card(x, t, flag)
        nm_raw_ok = bool(val and val[1] == "Raw" and not auc and not flag and not x.get("var") and x.get("country") not in SKIP_CC | {"CN"}
                         and (x.get("nm") == 1 or NMWORD.search(t)) and nm_ok
                         and not OTHER_SLAB.search(t) and not AU_GRADER.search(t) and not sus and ratio is not None and ratio >= 0.4)
        gem = GEM.get(val[0].get("pc")) if val and val[0].get("pc") else None
        gem_pc = val[0]["pc"] if gem else None
        gem_ok = nm_raw_ok
        if not gem and not x.get("lot"):
            gem_pc = GM.find(t)
            if gem_pc:
                gem_rm = GEM[gem_pc].get("raw_market") or 0
                gem_ok = (not auc and not flag and not x.get("var") and x.get("country") not in SKIP_CC | {"CN"}
                          and (x.get("nm") == 1 or bool(NMWORD.search(t))) and not OTHER_SLAB.search(t) and not SLAB.search(t) and not AU_GRADER.search(t)
                          and pl >= 0.4 * gem_rm and nm_ok)
        if gem_pc and gem_ok and not REPRINT.search(t):   # Classic Collection etc. reuse old numbers (4/102)
            g_ = GEM[gem_pc]
            gv_ = safe_gv(g_.get("v"), g_.get("thin"))
            vint_ = bool(GEM_VINTAGE.search(g_.get("set", "").replace("pokemon-", "")))
            o_ = outcomes(gv_, pl)
            rank_, judged7_, who_txt_ = sort_risk_10(who, gv_, pl, stock, str(x.get("seller") or "").lower() in tens_set)
            ev_ = exp_net(gv_, pl, vint_, judged7_, p9_of(g_))
            GEM_LIVE.setdefault(gem_pc, []).append({
                "id": i, "t": t[:90], "pl": round(pl), "cc": x.get("country") or "", "seller": x.get("seller") or "",
                "url": x.get("url") or f"https://www.ebay.com.au/itm/{i}", "shop": 1 if x.get("shop") else 0,
                "new": 1 if new else 0, "drop": 1 if drop else 0,
                "post?": 1 if (x.get("post") in (None, "") and not x.get("shop")) else 0,
                "stock": 1 if judged7_ else 0, "net7": o_["PSA 7"], "ev": ev_,
                "who": who, "rank": rank_, "who_txt": who_txt_,
                # a buy: at or under the max raw, still worth it on the realistic grade mix, and real upside at a 9
                "ok": 1 if (pl <= g_["max_raw"] and ev_ >= 0 and o_["PSA 9"] >= MIN_UPSIDE) else 0})
        if nm_raw_ok:
            gv = safe_gv(val[0]["g"], val[0].get("thin"))
            old = set_of(val[0]["label"]) in VINTAGE or str(val[0].get("num", "")).startswith("No.")
            want_g, low_g = ("PSA 8", "PSA 7") if old else ("PSA 9", "PSA 8")
            pw, plow = gv.get(want_g), gv.get(low_g)
            pr = gv.get("Raw")
            if pw and not val[0].get("src", "").startswith("PriceCharting"):
                pw = None   # hand-entered benchmarks aren't trusted for grading maths (they get re-read from PriceCharting over time)
            if pw and pr and pw > 15 * pr:
                pw = None   # graded price over 15x raw: usually a mismatched value, not a real spread
            if pw:
                o = outcomes(gv, pl)
                rank, judged7, who_txt = sort_risk_10(who, gv, pl, stock, str(x.get("seller") or "").lower() in tens_set)
                ev = exp_net(gv, pl, old, judged7, p9_of(gem))
                net_low = plow * SELL_KEEP - GRADE_COST - pl if plow else None
                want_net = pw * SELL_KEEP - GRADE_COST - pl
                if (want_net >= max(GRADE_MIN_NET, GRADE_MIN_SHARE * pl) and (net_low is None or net_low >= -GRADE_MAX_LOSS * pl)
                        and ev >= 0 and o["PSA 9"] >= MIN_UPSIDE):
                    gp, gp_net = True, ev
                    thin = [g for g in ("PSA 7", "PSA 8", "PSA 9", "PSA 10") if g in (val[0].get("thin") or []) and gv.get(g)]
                    gp_why = (f"grade play: A${pl:,.0f} landed raw{gst_of(pl, p)} → PSA 7 ~A${grade_price(gv, 'PSA 7'):,} · "
                              f"PSA 8 ~A${grade_price(gv, 'PSA 8'):,} · PSA 9 ~A${grade_price(gv, 'PSA 9'):,}"
                              + (f" · PSA 10 ~A${gv['PSA 10']:,}" if gv.get("PSA 10") else "")
                              + f"; net after A${GRADE_COST} grading and fees: {outcome_txt(o, ev, judged7, who_txt)}"
                              + (f" ({', '.join(thin)} rest on few sales)" if thin else "")
                              + f" — {val[0]['src'].split('(')[0].strip()}. Check the photos: raw 'NM' is the seller's word")
                    cs = [GRADE_CAT] + [c for c in cs if c != GRADE_CAT]
        if gem and nm_raw_ok:
            gem_txt = (f"gem rate {gem['gem'] * 100:.0f}% ({gem['n10']:,} PSA 10s of {gem['total']:,} graded); "
                       f"{'safe' if gem['kind'] == 'SAFE' else '10 hunt'} max raw A${gem['max_raw']:,}")
            if gp:
                gp_why += f" · {gem_txt}"
            elif pl <= gem["max_raw"]:
                gv = safe_gv(gem["v"], gem.get("thin"))
                vint = bool(GEM_VINTAGE.search(gem.get("set", "").replace("pokemon-", "")))
                o = outcomes(gv, pl)
                rank, judged7, who_txt = sort_risk_10(who, gv, pl, stock, str(x.get("seller") or "").lower() in tens_set)
                ev = exp_net(gv, pl, vint, judged7, p9_of(gem))
                if ev >= 0 and o["PSA 9"] >= MIN_UPSIDE:
                    gp, gp_net = True, ev
                    gp_why = (f"{'10 hunt' if gem['kind'] == 'HUNT' else 'gem target'}: A${pl:,.0f} landed raw{gst_of(pl, p)}, at or under "
                              f"the A${gem['max_raw']:,} max → PSA 8 ~A${gv.get('PSA 8', 0):,} · PSA 9 ~A${gv.get('PSA 9', 0):,} · "
                              f"PSA 10 ~A${gv.get('PSA 10', 0):,}; net: {outcome_txt(o, ev, judged7, who_txt)}; {gem_txt.split(';')[0]} — weekly gem-rate list "
                              f"({gem.get('checked', '')}). Only buy a copy that looks clean in the photos")
                    cs = [GRADE_CAT] + [c for c in cs if c != GRADE_CAT]
        tags = "".join(c for c, on in (("n", new), ("d", drop), ("r", bool(r.get("re"))), ("l", lowest), ("s", bool(slab)), ("g", gp), ("m", bool(x.get("var")))) if on)
        X[i] = [[cats.index(c) for c in cs], r["f"], r.get("pp") if drop else None, round(low[k], 2) if k in low else None,
                live_n.get(k, 0) if k else 0, val[2] if val else None, (val[0]["label"] + " · " + val[1]) if val else "", tags,
                (1 if base_g(val[1]) in (val[0].get("thin") or []) else 0) if val else 0,   # value rests on few sales
                search_words(val[0]) if val else "", (val[0].get("checked") or "") if val else ""]

        # binders & lots: no values, so the summary shows what's fresh or about to end, cheapest per card first
        if x.get("bulk"):
            if x.get("country") in SKIP_CC or BULK_CAT not in digest:
                continue
            if PLAYED_BAD.search(re.sub(r"\bHP\s?\d+|\d+\s?HP\b", "", t)) or flag:
                continue                     # played / damaged bundles are no use as show stock
            d = digest[BULK_CAT]
            d["total"] += 1
            d["new"] += bool(new)
            d["drops"] += bool(drop)
            n_cards, n_rare = bulk_count(t)
            filler = bool(BULK_FILLER.search(t)) and not n_rare     # "+ 50 bulk commons": the count isn't all rares
            # multi-option listing: eBay reports the cheapest option's price (often 10 cards), not the title's 100
            each_ok = n_cards and not filler and not x.get("var")
            BULK.append({"id": i, "t": t[:110], "pl": round(pl, 2), "n": n_cards,
                         "each": round(pl / n_cards, 2) if each_ok else None, "filler": 1 if filler else 0,
                         "lang": bulk_lang(t, x.get("country")), "tier": bulk_tier(t), "chase": bulk_chase(t),
                         "lp": 1 if played_grade(t, flag) else 0, "mix": 1 if bulk_mixed(t, n_cards) else 0,
                         "cc": x.get("country") or "", "seller": x.get("seller") or "",
                         "url": x.get("url") or f"https://www.ebay.com.au/itm/{i}", "auc": 1 if auc else 0,
                         "bids": x.get("bids") or 0, "ends_h": round(hours, 1) if (auc and hours is not None and hours > 0) else None,
                         "new": 1 if new else 0, "drop": 1 if drop else 0, "first": r["f"],
                         "graded": 1 if re.search(r"\b(psa|cgc|bgs|beckett|ace)\s?\d", t, re.I) else 0,
                         "post?": 1 if x.get("post") in (None, "") else 0,
                         "_h": (x, p, pl, auc, hours)})
            continue

        if x.get("lot"):
            if x.get("country") in SKIP_CC or LOTS_CAT not in digest:
                continue
            d = digest[LOTS_CAT]
            d["total"] += 1
            d["new"] += bool(new)
            d["drops"] += bool(drop)
            n_cards = None
            for m in re.finditer(r"\b(\d{1,4})\s?\+?\s?(?:[x×]\s)?(?:pokemon\s|pokémon\s|vintage\s|holo\s|assorted\s|mixed\s)*(?:cards|pcs|pieces|card lot)\b|(?:\bx|×)\s?(\d{1,4})\b|\blot of (\d{1,4})\b", t, re.I):
                n = int(m.group(1) or m.group(2) or m.group(3))
                if not 1995 <= n <= 2030:        # years ("2000 Pokemon cards") aren't card counts
                    n_cards = n
                    break
            score_old = len(LOT_OLD_E.findall(t))   # more named old sets / signs of age = higher up the list
            each = f"; {n_cards} cards ≈ A${pl / n_cards:,.2f} each" if n_cards and n_cards >= 10 else ""
            why, pri = "", 9
            if auc and hours is not None and 0 < hours <= AUCTION_HOURS:
                why, pri = f"auction ends in {hours:.0f}h: A${pl:,.0f}{gst_of(pl, p)} now, {x.get('bids') or 0} bids — the bid will rise", 1
            elif new or (r["f"] == today and not had_before):
                why, pri = f"new: A${pl:,.0f}{gst_of(pl, p)}{' (auction)' if auc else ''}", 0
            elif drop:
                why, pri = f"price dropped A${r['pp']:,.0f} → A${p:,.0f}", 2
            elif r.get("re") and not auc and r.get("p0") and p < r["p0"] * 0.95:
                why, pri = f"relisted cheaper (A${r['p0']:,.0f} → A${p:,.0f})", 2
            if why:
                d["hi"].append((pri, -score_old, pl,
                                hi_entry(i, x, t, p, pl, why + each + ". Check the photos for holos and condition", auc)))
            continue

        # digest: same rules as the finder's default view
        if slab:
            d = digest[SLAB_CAT]
            d["total"] += 1
            d["new"] += bool(new)
            d["drops"] += bool(drop)
            d["hi"].append((0, -(at7 + floor), p, dict(hi_entry(i, x, t, p, pl, slab_why, auc),
                                                       cond=flag.replace("damage: ", "") or ("NM" if x.get("nm") == 1 else ""))))
        if crack:
            d = digest[CRACK_CAT]
            d["total"] += 1
            d["new"] += bool(new)
            d["drops"] += bool(drop)
            d["hi"].append((0, -crack_net, pl, hi_entry(i, x, t, p, pl, crack_why, auc)))
        if gp:
            d = digest[GRADE_CAT]
            d["total"] += 1
            d["new"] += bool(new)
            d["drops"] += bool(drop)
            d["hi"].append((0, -gp_net, pl, hi_entry(i, x, t, p, pl, gp_why, auc)))
        ns, nv = NOSY.get(i) or {}, None
        if ns.get("v") == "missing" and not ns.get("first") and not NOSYM.search(t) and x.get("country") not in SKIP_CC:
            nv = V.find(t + " no symbol", x.get("nm") == 1)
            NOSY_FOUND.append((pl, x, nv, val))      # played copies and dear slabs too: they're listed with their tag
        if x.get("country") in SKIP_CC or x.get("flag"):
            continue
        sealed = bool(sealed_kind(x))
        if not sealed and ((MODERN.search(t) and not str(x.get("query") or "").startswith("+") and not x["shop"]) or SV_MEP.search(t)):
            continue
        if p > 1000 and SLAB.search(t):
            continue
        played = bool(PLAYED_T.search(re.sub(r"\bHP\s?\d+|\d+\s?HP\b", "", t))) and not SLAB.search(t)
        reason, pri, score = None, 9, 0
        gst = gst_of(pl, p)
        ask = None if (auc or not k) else ask_of(i, k, x.get("seller"))
        vs_next = round(pl / ask["next"], 3) if ask else None
        ask_ok = bool(ask and pl >= ASK_FLOOR * ask["med"])          # not so cheap it's probably a different card
        ask_txt = (f"next-cheapest other seller A${ask['next']:,.0f}, typical asking A${ask['med']:,.0f} across {ask['n']} sellers" if ask else "")
        thin_val = bool(val and base_g(val[1]) in (val[0].get("thin") or []))
        src = val[0]["src"].split("(")[0].strip() if val else ""
        relist_cheaper = bool(r.get("re") and not auc and r.get("p0") and p < r["p0"] * 0.95)
        if sealed:
            if ratio is not None and ratio < 0.6 and not auc:
                reason, pri, score = (f"A${pl:,.0f}, far under the A${val[2]:,.0f} RRP: check it's the English product and not a pre-order "
                                      f"deposit, a different size or another language"), 3, ratio
            elif ratio is not None and ratio <= 1.0 and not auc:
                reason, pri, score = (f"at or under RRP: A${pl:,.0f}{gst} vs A${val[2]:,.0f} {val[0]['label']} RRP"
                                      + (f" ({round((1 - ratio) * 100)}% under)" if ratio < 0.995 else "")), 0, ratio
            elif drop:
                reason, pri, score = f"price dropped A${r['pp']:,.0f} → A${p:,.0f}", 1, p / r["pp"]
        elif played:
            pass  # played copy (shop titles carry [HP] / [MP] etc.; eBay ones are already flagged)
        elif x.get("var"):
            pass  # multi-option listing: the price eBay reports may belong to a different option than the title's card
        elif ratio is not None and ratio < 0.4:
            pass  # far too cheap for the card: nearly always a reprint, fake, wrong version or played copy; not a highlight
        elif ratio is not None and ratio < CN_RAW_MIN and x.get("country") == "CN" and val[1] == "Raw":
            pass  # raw cards from China far under value: usually fakes
        elif ratio is not None and ratio <= UNDER_HI and sus:
            pass  # most live copies sit under this value too, so the value (or the card match) is what's wrong: listed under
                  # "Values to recheck", never as a deal
        elif ratio is not None and ratio <= UNDER_HI and val[1] == "Raw" and pl < RAW_HI_MIN and val[2] * AU_RESALE - pl < RAW_HI_GAP:
            pass  # cheap raw single with only a few dollars in it: under value, but not worth a highlight
        elif ratio is not None and ratio <= UNDER_HI and ask and pl > ask["next"] * CHEAPER_ELSEWHERE:
            pass  # under value, but another seller has the same card well cheaper: that one is the deal, not this
        elif ratio is not None and ratio <= UNDER_HI and not auc:
            reason, pri, score = (f"A${pl:,.0f} landed{gst}, {round((1 - ratio) * 100)}% under A${val[2]:,} value, A${val[2] * AU_RESALE:,.0f} at Australian resale ({val[1]}, {src}"
                                  + (", few sales" if thin_val else "") + ")"
                                  + (f"; {ask_txt}" if ask else "")), 0, ratio
        elif auc:
            ends = ""
            if hours is not None:
                try:
                    ends = datetime.fromisoformat(str(x["ends"]).replace("Z", "+00:00")).astimezone(SYD).strftime(" (%a %-I:%M%p)").replace("AM", "am").replace("PM", "pm")
                except Exception:
                    ends = ""
            if (ratio is not None and hours is not None and 0 < hours <= AUCTION_HOURS and ratio <= AUCTION_RATIO
                    and not sus and not (x.get("country") == "CN" and val[1] == "Raw" and ratio < CN_RAW_MIN)):
                reason, pri, score = (f"auction ends in {hours:.0f}h{ends}: A${pl:,.0f}{gst} now, {round((1 - ratio) * 100)}% under A${val[2]:,} value "
                                      f"({val[1]}; {x.get('bids') or 0} bids) — the bid will rise"), 1, ratio
            elif ratio is None and k and hours is not None and 0 < hours <= AUCTION_HOURS and not MODERN.search(t) and not NEWER.search(t):
                aa = ask_of(i, k, x.get("seller"))
                if aa and ASK_FLOOR * aa["med"] <= pl <= 0.6 * aa["next"]:
                    reason, pri, score = (f"auction ends in {hours:.0f}h{ends}: A${pl:,.0f}{gst} now, no sold value yet; "
                                          f"cheapest Buy It Now from another seller A${aa['next']:,.0f} ({x.get('bids') or 0} bids) — the bid will rise"), 3, pl / aa["next"]
        else:
            signal = (f"price dropped A${r['pp']:,.0f} → A${p:,.0f}" if drop else
                      f"relisted cheaper (A${r['p0']:,.0f} → A${p:,.0f})" if relist_cheaper else
                      f"new, cheapest of {seen_n[k]} copies seen in 30 days" if (new and lowest) else "")
            under_next = vs_next is not None and vs_next <= ASK_DEAL and ask_ok
            if ratio is not None:
                if ratio <= 1.0 and (signal or under_next):
                    reason, pri, score = (f"{signal or f'{round((1 - vs_next) * 100)}% under the next-cheapest other seller'}; "
                                          f"A${pl:,.0f} landed{gst} is {round(ratio * 100)}% of A${val[2]:,} value ({val[1]}, {src}"
                                          + (", few sales" if thin_val else "") + ")"), 2, ratio
                elif thin_val and under_next:
                    reason, pri, score = (f"{signal + '; ' if signal else ''}A${pl:,.0f} landed{gst} is over the A${val[2]:,} value ({val[1]}), but that "
                                          f"rests on few sales, and it's {round((1 - vs_next) * 100)}% under the {ask_txt}"), 3, vs_next
                # otherwise it's over what the card sells for: not a highlight, however it compares with other listings
            elif pl >= ASK_MIN_PRICE and not MODERN.search(t) and not NEWER.search(t):
                if under_next:
                    reason, pri, score = ((signal + "; " if signal else "") + f"no sold value yet — A${pl:,.0f} landed{gst}, "
                                          f"{round((1 - vs_next) * 100)}% under the {ask_txt}"), 2, vs_next
                elif signal and vs_next is not None and vs_next <= 1.0 and ask_ok:
                    reason, pri, score = (f"{signal}; no sold value yet — A${pl:,.0f} landed{gst}, the cheapest live copy "
                                          f"({ask_txt})"), 3, vs_next
        if nv and not auc and pl <= UNDER_HI * nv[2]:
            reason, pri, score = (f"the photo shows no Jungle set symbol and the title doesn't mention it: A${pl:,.0f} landed{gst} against A${nv[2]:,} for the "
                                  f"no-symbol error ({nv[1]}). Check the photos"), 0, pl / nv[2]
        for c in ([c for c in cs if c not in (SLAB_CAT, GRADE_CAT, CRACK_CAT)] or ["Other"]):
            d = digest[c]
            d["total"] += 1
            d["new"] += bool(new)
            d["drops"] += bool(drop)
            d["relisted"] += bool(r.get("re"))
            d["under"] += bool(ratio is not None and ((0.6 <= ratio <= 1.0) if sealed else 0.4 <= ratio <= UNDER_HI) and not auc and not sus)
            if reason:
                d["hi"].append((pri, score, pl, hi_entry(i, x, t, p, pl, reason + (f" · shop listing, last checked {shop_seen}" if x["shop"] and shop_seen else ""), auc)))
    # SIR/SAR & IR/AR bulk: judge each bundle's price per card against the other live bundles of the same rarity and
    # language (median), then score for card-show stock: cheaper per card, Australian seller (arrives in time, no
    # GST), buy now (auctions climb), chase Pokemon in it, Near Mint. Best value = the cheapest quarter of its group.
    groups = {}
    for b in BULK:
        if b["each"] and b["n"] >= 3 and not b["mix"] and b["lang"] in ("EN", "JP"):
            groups.setdefault((b["tier"], b["lang"]), []).append(b["each"])
    med = {k: sorted(v)[len(v) // 2] for k, v in groups.items() if len(v) >= 4}
    q1 = {k: sorted(v)[max(0, len(v) // 4 - 1)] for k, v in groups.items() if len(v) >= 8}
    for b in BULK:
        k = (b["tier"], b["lang"])
        b["vs"] = round(b["each"] / med[k], 2) if b["each"] and not b["mix"] and k in med else None    # 0.6 = 40% under the typical bundle
        sc = b["vs"] if b["vs"] is not None else 1.6 if b["each"] else 2.5
        sc *= (1.15 if b["auc"] else 1) * (0.92 if b["cc"] in ("AU", "NZ") else 1) * (0.9 if b["chase"] else 1)
        sc *= (2.0 if b["lp"] else 1) * (1.05 if b["post?"] else 1) * (1.2 if (b["n"] or 0) < 3 else 1)
        sc *= (1.6 if b["lang"] in ("CN", "KR", "other") else 1)
        b["score"] = round(sc, 3)
        b["best"] = 1 if (k in q1 and b["each"] and b["each"] <= q1[k] and not b["mix"] and not b["auc"] and not b["lp"]
                          and b["lang"] in ("EN", "JP") and (b["n"] or 0) >= 3) else 0
        x_, p_, pl_, auc_, hours_ = b.pop("_h")
        why = ""
        if b["best"]:
            why = (f"best-value bundle: A${b['each']:,.2f} each for {b['n']} {b['tier']} ({b['lang']}), "
                   f"{round((1 - b['vs']) * 100)}% under the typical live bundle")
        elif b["new"] or b["drop"] or (b["auc"] and hours_ is not None and 0 < hours_ <= AUCTION_HOURS):
            why = (f"auction ends in {hours_:.0f}h: A${pl_:,.0f} now, {b['bids']} bids" if b["auc"] and hours_ is not None and 0 < hours_ <= AUCTION_HOURS
                   else "price dropped" if b["drop"] else f"new: A${pl_:,.0f}")
            why += f"; {b['n']} cards ≈ A${b['each']:,.2f} each" if b["each"] else "; card count not clear from the title"
        if why and BULK_CAT in digest:
            digest[BULK_CAT]["hi"].append((0 if b["best"] else 1, 0, b["score"], hi_entry(
                b["id"], x_, x_.get("title", ""), p_, pl_, why + (f" · chase: {', '.join(b['chase'])}" if b["chase"] else "")
                + ". Check the photos: every card, condition, language", auc_)))
    for d in digest.values():
        # one line per card: the best copy, with a count of the other highlighted copies of the same card
        kept, seen_k = [], {}
        for h in sorted(d["hi"], key=lambda h: h[:3]):
            ck = h[3].get("ck")
            if ck and ck in seen_k:
                seen_k[ck]["more"] = seen_k[ck].get("more", 0) + 1
                continue
            if ck:
                seen_k[ck] = h[3]
            kept.append(h[3])
        for h in kept:
            if h.get("more"):
                h["why"] += f" (+{h['more']} more cop{'ies' if h['more'] > 1 else 'y'} also flagged)"
        d["hi"] = kept[:15 if d["cat"] in (LOTS_CAT, BULK_CAT) else 12 if d["cat"] in (SLAB_CAT, GRADE_CAT, CRACK_CAT) else 8]
    order = [c for c in cats if digest[c]["total"]] + (["Other"] if digest["Other"]["total"] else [])
    # gem buys: each target's cheapest live NM raw copies (one per seller), and the ranked list of those at or under max raw
    gem_live, gem_buys = {}, []
    for pc, cps in GEM_LIVE.items():
        by_seller = {}
        for cp in sorted(cps, key=lambda c: c["pl"]):
            by_seller.setdefault(cp["seller"].lower() or cp["id"], cp)
        cps = sorted(by_seller.values(), key=lambda c: c["pl"])[:GEM_LIVE_KEEP]
        gem_live[pc] = cps
        g = GEM[pc]
        for cp in cps:
            if cp["ok"]:
                v = safe_gv(g.get("v"), g.get("thin"))
                net8 = round(grade_price(v, "PSA 8") * SELL_KEEP - GRADE_COST - cp["pl"])
                net9 = round(grade_price(v, "PSA 9") * SELL_KEEP - GRADE_COST - cp["pl"])
                gem_buys.append({**cp, "pc": pc, "name": g.get("name", ""), "set": g.get("set", ""), "kind": g["kind"],
                                 "max_raw": g["max_raw"], "room": g["max_raw"] - cp["pl"], "gem": g.get("gem"),
                                 "v": v, "net8": net8, "net9": net9})
    # real photos before stock ones, then the most expected profit on the realistic grade mix
    gem_buys.sort(key=lambda b: (b.get("rank", 2), -b.get("ev", 0)))
    # SIR/SAR bundles: cheapest per card first (bundles of 3+ with a count), then the rest by price
    bulk = sorted(BULK, key=lambda b: b["score"])

    H = {"updated": today, "ids": ids}
    json.dump(H, open(P("history.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump({"day": today, "cats": cats + ["Other"], "x": X}, open(P("enrich.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    tot = {"listings": len(cur), "new": sum(1 for v in X.values() if "n" in v[7]), "drops": sum(1 for v in X.values() if "d" in v[7]),
           "relisted": sum(1 for v in X.values() if "r" in v[7]), "valued": sum(1 for v in X.values() if v[5])}
    sus_list = sorted(suspect.values(), key=lambda v: -v["value"])
    json.dump({"day": today, "generated": L.get("generated"), "totals": tot, "first_day": not had_before, "warnings": ebay_warnings(L),
               "categories": [digest[c] for c in order], "suspect_values": sus_list,
               "gem_live": gem_live, "gem_buys": gem_buys, "bulk": bulk},
              open(P("digest.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump({"day": today, "items": sorted(JP_STOCK, key=lambda r: (r["r"] is None, r["r"] or 9))},
              open(P("jpstock.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    # values_refresh.py re-reads these cards' PriceCharting pages first on the next run
    json.dump({"day": today, "cards": sus_list}, open(P("values_suspect.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    md = [f"# Slab Finder summary {today}"] + ebay_warnings(L) + [
          f"{tot['listings']:,} live listings · {tot['new']:,} new · {tot['drops']:,} price drops · {tot['relisted']:,} relisted · {tot['valued']:,} with a card value",
          "Default view: no US/UK/CA sellers, damaged/reprint/wrong-grader tags hidden, slabs over A$1,000 hidden. "
          "Prices are landed (postage, plus GST on overseas items). Highlights need a sold value at or under the price, "
          "or, where there's no sold value yet, a price well under the other live copies.", ""]
    if bulk:
        md.append(f"## SIR/SAR & IR/AR bulk — {len(bulk)} bundles live, best value for show stock first")
        md.append("Ranked by price per card against other live bundles of the same rarity and language, then Australian "
                  "sellers, buy now, chase Pokemon and condition. Landed prices (GST on overseas items). Card counts come from "
                  "the titles. Check the photos for every card, condition and language before buying.")
        for b in bulk[:15]:
            md.append(f"- {'⭐ ' if b['best'] else ''}{'A$%.2f each · ' % b['each'] if b['each'] else ''}"
                      f"{'%d%% under typical · ' % round((1 - b['vs']) * 100) if b.get('vs') and b['vs'] < 1 else ''}A${b['pl']:,.0f}"
                      f"{' for %d' % b['n'] if b['n'] else ' (count not stated)'} · {b['tier']} · {b['lang']} · {b['cc']}, {b['seller']}"
                      f"{' · auction, %d bids' % b['bids'] if b['auc'] else ''}{' · new' if b['new'] else ''}"
                      f"{' · price drop' if b['drop'] else ''} — {b['t'][:80]} {b['url']}")
        md.append("")
    # listings whose photo shows a dearer card than the title or price (photocheck.py); listed until they sell
    found = [(r_, cur[i]) for i, r_ in PHOTO.items() if r_.get("v") == "dearer" and i in cur and not cur[i].get("flag", "").startswith("damage")]
    if found:
        found.sort(key=lambda q: -(q[0].get("lo") or 0) / max(q[0].get("p") or 1, 1))
        md.append(f"## Photo finds — {len(found)} listings where the photo looks like a dearer card than the title")
        md.append("Usually a vague or wrong auto-written title. Open the photos before buying: this can't see condition, 1st Edition stamps, reverse holo or fakes.")
        for r_, x in found[:12]:
            md.append(f"- A${r_.get('p') or 0:,.0f} {x.get('title', '')[:80]} ({x.get('country')}, {x.get('seller')}): photo looks like "
                      f"{r_.get('shows')} ({r_.get('set')}), raw ~A${r_.get('lo') or 0:,} {x.get('url')}")
        md.append("")
    if NOSY_FOUND:
        md.append(f"## Unlabelled no-symbol Jungle cards — {len(NOSY_FOUND)} listings where the photo shows no set symbol")
        md.append("The title doesn't say it, so these stay priced as the ordinary card everywhere else. Open the photos and check the spot "
                  "under the picture's bottom right corner before paying the error-card price.")
        for pl_, x, n_, o_ in sorted(NOSY_FOUND, key=lambda q: q[0] / (q[2][2] if q[2] else 1e9)):
            md.append(f"- A${pl_:,.0f}{' (auction)' if 'AUCTION' in (x.get('options') or []) else ''} {x.get('title', '')[:80]} ({x.get('country')}, {x.get('seller')}): "
                      + (f"no-symbol value A${n_[2]:,} ({n_[1]})" if n_ else "no-symbol value not known for this grade")
                      + (f", ordinary A${o_[2]:,}" if o_ else "") + (f" · {x['flag']}" if x.get("flag") else "") + f" {x.get('url')}")
        md.append("")
    if gem_buys:
        md.append(f"## Gem buys — {len(gem_buys)} live NM raw copies at or under their max raw (weekly gem-rate list)")
        md.append("Only NM copies that still pay on a realistic grade mix (30% PSA 7, 50% PSA 8, up to 20% PSA 9 — fewer for cards that rarely "
                  f"get a 9; WotC and e-Card cards a grade lower; PSA 10s not counted) with at least A${MIN_UPSIDE} profit at a PSA 9. "
                  "Sorted by who's selling, then expected profit: pawn shops and general sellers first (they don't sort "
                  "for grading), then private sellers and condition-ranked JP shops, then card shops. Last, judged near a PSA 7: "
                  f"stock or single-photo listings, and card shops selling raw at under 1/{SORTED_PREMIUM} of the PSA 9 price "
                  f"(they'd have graded a copy that looked like a 9). Net = after A${GRADE_COST} all-in grading, with graded values counted at "
                  f"{round(AU_RESALE * 100)}% (Australian resale) less eBay fees, and thin-sales grades at {round(THIN_KEEP * 100)}%.")
        sg = lambda n: ("+" if n >= 0 else "−") + f"A${abs(n):,}"
        for b in gem_buys[:20]:
            v = b["v"]
            md.append(f"- A${b['pl']:,} {b['name'].split('   ')[0]} ({b['set'].replace('pokemon-', '')}) · "
                      f"{'SAFE' if b['kind'] == 'SAFE' else '10 hunt'} · expected {sg(b.get('ev', 0))} · "
                      f"PSA 7 {sg(b.get('net7', 0))} · PSA 8 ~A${grade_price(v, 'PSA 8'):,} ({sg(b['net8'])}) · "
                      f"PSA 9 ~A${grade_price(v, 'PSA 9'):,} ({sg(b['net9'])}) · "
                      f"PSA 10 ~A${v.get('PSA 10', 0):,} · gem {b['gem'] * 100:.1f}% · max A${b['max_raw']:,} · {b['cc']}, {b['seller']}"
                      f" · {b.get('who_txt', '')}{' (judged near PSA 7)' if b.get('stock') else ''}"
                      f"{' · new' if b['new'] else ''}{' · price drop' if b['drop'] else ''} {b['url']}")
        md.append("")
    for c in order:
        d = digest[c]
        md.append(f"## {c}{' (want list)' if d['want'] else ''} — {d['total']:,} listings, {d['new']} new, {d['drops']} drops, {d['under']} under value")
        for h in d["hi"][:5]:
            md.append(f"- A${h.get('pl', h['p']):,.0f} {h['t']} ({h['cc']}, {h['seller']}{', auction' if h['auc'] else ''}"
                      f"{', + postage' if h.get('post?') else ''}): {h['why']} {h['url']}")
        md.append("")
    if sus_list:
        md.append(f"## Values to recheck — {len(sus_list)}")
        md.append("Most live copies sit well under these values, so the value or the card match is probably off. Not counted as under value.")
        for v in sus_list[:15]:
            md.append(f"- {v['label']} {v['grade']}: A${v['value']:,} value; {v['under']} of {v['copies']} copies under it "
                      f"({v['sellers']} seller{'s' if v['sellers'] != 1 else ''}, typical copy {round(v['median_ratio'] * 100)}% of value)")
        md.append("")
    open(P("digest.md"), "w", encoding="utf-8").write("\n".join(md))
    print(f"enrich: {tot}; {len(ids)} listings in 30-day history; {len(order)} categories")


if __name__ == "__main__":
    main()
