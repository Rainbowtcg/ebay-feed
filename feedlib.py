"""Shared helpers for the Vintage Slab Finder feed (used by ebay_search.py, enrich.py and build_feed.py).

- categories(): reads the "# ---------- Name ----------" headings in queries.txt
- QueryMatcher: tests a listing title against every search line, so a card found by one search
  is also filed under every other want-list category it fits
- card_key(): "same card" test used for price comparisons (number + set + variant + grade + language + name)
- grade_of(), land_aud(): grade label and landed A$ price for a listing
"""
import json, os, re, unicodedata

# A$ per unit. Built-in fallback only: fx.py refreshes rates.json at the start of every scan.
FX = {'AUD': 1, 'JPY': 0.00948, 'USD': 1.536, 'HKD': 0.1813, 'GBP': 1.9062, 'KRW': 0.001073,
      'SGD': 1.1138, 'CAD': 1.03, 'NZD': 0.91, 'EUR': 1.65}
try:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "rates.json"), encoding="utf-8") as _f:
        FX.update({k: float(v) for k, v in json.load(_f)["aud_per_unit"].items() if k in FX and float(v) > 0})
except (OSError, ValueError, KeyError, TypeError, AttributeError):
    pass


def norm(s):
    """Lower case, full-width -> normal, accents dropped (é -> e). Applied to titles and queries alike."""
    s = unicodedata.normalize("NFKC", s or "")
    s = "".join(c for c in unicodedata.normalize("NFD", s) if not unicodedata.combining(c))
    return s.lower().replace("’", "'")


# ---------------------------------------------------------------- categories
HEAD = re.compile(r"^#\s*-{3,}\s*(.+?)\s*-*\s*$")


def categories(path):
    """[(search line, category)] in file order. Category = the nearest "# ---------- X ----------" heading above.
    Text in brackets or after a comma is dropped from the category name ("Mew (every spelling)" -> "Mew")."""
    out, cat = [], "Other"
    for line in open(path, encoding="utf-8"):
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            m = HEAD.match(s)
            if m:
                cat = re.sub(r"\s*\(.*?\)\s*", " ", m.group(1)).split(",")[0].strip(" -") or "Other"
            continue
        out.append((s, cat))
    return out


# ---------------------------------------------------------------- eBay-style query matching on titles
IGNORE = {"pokemon", "pokémon", "card", "cards", "tcg"}


def _tokens(q):
    """Split an eBay query into groups. Each group is (negate, [alternatives]); an alternative is a phrase."""
    q = q.lstrip("+").strip()
    toks, i = [], 0
    while i < len(q):
        c = q[i]
        if c.isspace():
            i += 1
            continue
        neg = False
        if c == "-" and i + 1 < len(q) and not q[i + 1].isspace():
            neg, i = True, i + 1
            c = q[i]
        if c == "(":
            j = q.find(")", i)
            j = len(q) if j < 0 else j
            alts = [a.strip().strip('"') for a in re.findall(r'"[^"]*"|[^,]+', q[i + 1:j])]
            toks.append((neg, [a for a in alts if a]))
            i = j + 1
        elif c == '"':
            j = q.find('"', i + 1)
            j = len(q) if j < 0 else j
            toks.append((neg, [q[i + 1:j]]))
            i = j + 1
        else:
            j = i
            while j < len(q) and not q[j].isspace():
                j += 1
            if not q[i:j].startswith("@"):  # @pawn, @trusted, @c=AU,JP, @nonm are run options, not title words
                toks.append((neg, [q[i:j]]))
            i = j
    return toks


def line_options(line):
    """Split a queries.txt line into (eBay search text, options). Options are the @words:
    @pawn     run against the pawn-shop sellers only (AU)
    @trusted  run against the sellers in trusted_sellers.txt only
    @c=AU,JP  run only in these countries instead of all of them
    @nonm     skip the extra "Near Mint or Better" pass (halves the calls)
    @sport    sports cards (soccer autos): searched outside the Pokemon card category, no NM pass
    @bulk     modern SIR/SAR bundles for card-show stock: kept like lots, ranked by price per card"""
    opts, words = {}, []
    for w in line.lstrip("+").split():
        if w.startswith("@"):
            k, _, v = w[1:].partition("=")
            opts[k.lower()] = [c.strip().upper() for c in v.split(",") if c.strip()] if v else True
        else:
            words.append(w)
    return " ".join(words), opts


def _alt_rx(a):
    a = norm(a)
    if not a.isascii():
        return re.compile(re.escape(a))
    a = re.escape(a).replace(r"\ ", r"[\s\-]*")
    return re.compile(r"(?<![a-z0-9])" + a + r"(?![a-z0-9])")


class QueryMatcher:
    def __init__(self, lines):
        self.q = []
        for line in lines:
            groups = []
            for neg, alts in _tokens(line):
                if not neg:                          # "-pokemon" must still exclude; only positive filler words are dropped
                    alts = [a for a in alts if norm(a) not in IGNORE]
                if alts:
                    groups.append((neg, [_alt_rx(a) for a in alts]))
            if any(not n for n, _ in groups):
                self.q.append((line, groups))

    def matches(self, title):
        t = norm(title)
        out = []
        for line, groups in self.q:
            ok = True
            for neg, rxs in groups:
                hit = any(r.search(t) for r in rxs)
                if hit == neg:
                    ok = False
                    break
            if ok:
                out.append(line)
        return out


# ---------------------------------------------------------------- same-card key
NUM = re.compile(r"\b(\d{1,3}a?)\s*/\s*(\d{2,3})\b|\b(\d{3})\s*/\s*([A-Z]{1,4})-?P\b|\b(SWSH|SM|XY|BW|DP|HGSS|SVP?)\s?(\d{1,3})\b", re.I)
JPNUM = re.compile(r"(?:#|\bNo\.?\s?)0*(\d{1,3})\b", re.I)
# small graders whose slabs aren't PSA/CGC/BGS/TAG/ACE/SGC: a "GMA 6 ... EX-NM" title is a graded card, not a raw NM one
MINOR_GRADER = re.compile(r"\b(GMA|AGS|ICG|CCIC|CIC|PCA|MNT|HGA|KSA|BCCG|ARS|PGS|EGS|DSG|ZGS|PGA|CGA|OCE|TGA|GAG)\s*(?:gem\s*(?:mint|mt)|mint)?\s*-?\s*(10|9\.5|9|8\.5|8|7\.5|7|6|5|4|3|2|1)\b", re.I)
GRADE = re.compile(r"\b(PSA|CGC|BGS|BECKETT|ACE|TAG|SGC)\s*(?:gem\s*(?:mint|mt)|mint|nm-?mt|pristine|black label)?\s*-?\s*(10|9\.5|9|8\.5|8|7\.5|7|6|5|4|3|2|1)\b", re.I)

# set names -> short code. English and Japanese set names; first match wins, so longer names come first.
SETS = [
    ("base set 2", "B2"), ("shadowless", "BS"), ("base set", "BS"), ("jungle", "JU"), ("fossil", "FO"),
    ("team rocket returns", "TRR"), ("rocket gang strikes back", "TRR"), ("team rocket", "TR"), ("rocket gang", "TR"),
    ("gym heroes", "G1"), ("leaders' stadium", "G1"), ("leaders stadium", "G1"), ("gym challenge", "G2"), ("challenge from the darkness", "G2"),
    ("neo genesis", "N1"), ("gold, silver, to a new world", "N1"), ("new world", "N1"), ("neo discovery", "N2"), ("crossing the ruins", "N2"),
    ("neo revelation", "N3"), ("awakening legends", "N3"), ("neo destiny", "N4"), ("darkness, and to light", "N4"), ("darkness and to light", "N4"),
    ("southern island", "SI"), ("legendary collection", "LC"), ("expedition", "EXP"), ("base expansion pack", "EXP"), ("aquapolis", "AQ"),
    ("skyridge", "SK"), ("mysterious mountains", "e5"), ("split earth", "e4"), ("wind from the sea", "e3"), ("town on no map", "e2"),
    ("ruby", "RS"), ("sandstorm", "SS"), ("dragon frontiers", "DF"), ("team magma vs team aqua", "MA"), ("hidden legends", "HL"),
    ("firered", "RG"), ("fire red", "RG"), ("deoxys", "DX"), ("emerald", "EM"), ("unseen forces", "UF"), ("golden sky", "UF"),
    ("delta species", "DS"), ("holon research tower", "DS"), ("legend maker", "LM"), ("holon phantom", "HP"),
    ("crystal guardians", "CG"), ("miracle crystal", "CG"), ("power keepers", "PK"), ("offense and defense", "DF"),
    ("diamond", "DP"), ("mysterious treasures", "MT"), ("secret wonders", "SW"), ("great encounters", "GE"), ("majestic dawn", "MD"),
    ("legends awakened", "LA"), ("stormfront", "SF"), ("rising rivals", "RR"), ("supreme victors", "SV"), ("arceus", "AR"),
    ("heartgold", "HS"), ("unleashed", "UL"), ("undaunted", "UD"), ("triumphant", "TM"), ("call of legends", "CL"),
    ("emerging powers", "EPO"), ("noble victories", "NVI"), ("next destinies", "NXD"), ("dark explorers", "DEX"),
    ("dragons exalted", "DRX"), ("dragon vault", "DRV"), ("boundaries crossed", "BCR"), ("plasma storm", "PLS"),
    ("plasma freeze", "PLF"), ("plasma blast", "PLB"), ("legendary treasures", "LTR"), ("black collection", "BW1"), ("white collection", "BW1"),
    ("red collection", "BW2"), ("cold flare", "BW6"), ("freeze bolt", "BW6"), ("plasma gale", "BW7"), ("spiral force", "BW8"),
    ("thunder knuckle", "BW8"), ("megalo cannon", "BW9"), ("shiny collection", "BWS"), ("ex battle boost", "EBB"),
    ("flashfire", "FLF"), ("furious fists", "FFI"), ("phantom forces", "PHF"), ("primal clash", "PRC"), ("roaring skies", "ROS"),
    ("ancient origins", "AOR"), ("breakthrough", "BKT"), ("breakpoint", "BKP"), ("generations", "GEN"), ("fates collide", "FCO"),
    ("steam siege", "STS"), ("evolutions", "EVO"), ("best of xy", "BXY"), ("rising fist", "XY3"), ("dream shine", "CP5"),
    ("mythical & legendary", "CP5"), ("mythical and legendary", "CP5"), ("cp5", "CP5"), ("cp4", "CP4"), ("premium champion", "CP4"),
    ("cp3", "CP3"), ("pokekyun", "CP3"), ("cp2", "CP2"), ("legendary shine", "CP2"), ("cp1 ", "CP1"), ("double crisis", "CP1"),
    ("20th anniversary", "CP6"), ("dpbp", "DPBP"), ("shining darkness", "DP3"), ("vs ", "VS"), ("pokemon vs", "VS"), ("web ", "WEB"),
    ("celebrations", "CEL"), ("classic collection", "CEL"), ("151", "151"),
]
VARIANTS = [
    ("1st", re.compile(r"\b1st\b|first ed|1ed\b|初版", re.I)),
    ("shadowless", re.compile(r"shadowless", re.I)),
    ("rev", re.compile(r"(?<!non[- ])(?<!non)(?<!not )(?<!not a )(?:reverse|rev\.? ?holo|mirror|master ?ball|poke ?ball|パラレル|ミラー)", re.I)),   # "Non-Reverse" is the plain card
    ("stamp", re.compile(r"stamp(ed)?\b|staff|prerelease|pre-release|league|winner", re.I)),
    ("goldstar", re.compile(r"gold ?star|☆", re.I)),
    ("nonholo", re.compile(r"non[- ]?holo", re.I)),
]
REPRINT = re.compile(r"jumbo|oversi[sz]ed|celebrations|classic collection|25th|30th|20th anniv|anniversary|\bcp6\b|reprint|復刻", re.I)
STOP = set(("pokemon pokémon card cards tcg japanese japan english psa cgc bgs gem mint mt nm near holo rare promo the 1st edition ed graded jp jpn "
            "of in game base set jungle fossil team rocket gym heroes challenge neo genesis discovery revelation destiny expedition aquapolis skyridge "
            "legendary collection unlimited shadowless generations radiant evolutions celebrations dragon frontiers crystal guardians holon "
            "phantoms delta species pocket monsters wotc vintage black star secret full art reverse first ultra super from with and for new "
            "lp mp hp near-mint condition grade free post shipping ship rank stamp stamped mirror sealed lot vs").split())
JPRX = re.compile(r"japan|\bjpn?\b|日本|ポケモン", re.I)
LANGS = [("XX", re.compile(r"\bpt\.\s?nm\b|\bnm\s?pt\b\.?|\b(russian|spanish|espa[nñ]ol|german|deutsch|french|fran[cç]ais|\bvf\b|italian|italiano|portuguese|portugu[eê]s|brazilian|dutch|polish|thai|indonesian)\b", re.I)),
         ("KR", re.compile(r"korean|\bkor\b|한국|포켓몬", re.I)), ("CN", re.compile(r"chinese|\bs-chinese|\bt-chinese|中文|简体|繁體", re.I)),
         ("JP", JPRX)]


# Japanese titles that never say "Japanese": old back cards, kana in the title, Pocket Monsters, and Pokédex-style
# "No.230" numbering with no English set number (x/102)
JP_HINT = re.compile(r"old[\s-]?back|[\u3040-\u30ff]|pocket monsters?|\bcarddass\b|\bvending\b|\bbandai\b|\bdpbp\b|"
                     r"crossing the ruins|darkness,? and to light|awakening legends|gold,? silver,? (to )?(a )?new world|"
                     r"space[- ]time creation|shining darkness|split earth|mysterious mountains|town on no map|wind from the sea", re.I)
JP_NO = re.compile(r"\bNo\.\s?\d{1,3}\b")


def lang_of(title):
    for code, rx in LANGS:
        if rx.search(title):
            return code
    if JP_HINT.search(title) or (JP_NO.search(title) and not NUM.search(title)):
        return "JP"
    return "EN"


def grade_of(title):
    """'PSA 10', 'CGC 9.5', 'Raw' (NM raw), or '' (raw, condition unknown/played)."""
    g = GRADE.search(title)
    if g:
        co = g.group(1).upper().replace("BECKETT", "BGS")
        return f"{co} {g.group(2)}"
    if re.search(r"\b(graded|slab)\b", title, re.I) or MINOR_GRADER.search(title):
        return "graded?"   # graded, or slabbed by a small grader (GMA 6, AGS 9...): never priced as a raw card
    if re.search(r"near mint|\bnm\b|\bmint\b|美品", title, re.I):
        return "Raw"
    return ""


# eBay's condition for slabs, in each site language it comes back in
GRADED_COND = re.compile(r"^(graded|bewertet|valutata|clasificada|grad[eé]e|professionally graded|new|sealed)", re.I)
HEDGED = re.compile(r"ready|worthy|potential|possib|contender|candidate|\?|equiv|could|grade[- ]?able|not psa|\braw\b|ungraded", re.I)


def unproven(x):
    """Title gives a slab grade ("PSA 9") but the seller marked the card as not graded. Some are real slabs filed under
    the wrong condition, others are raw cards or another company's slab, so none is valued as a slab until the item page
    has confirmed the grader. Shops don't state a condition and are left alone."""
    c = str(x.get("condition") or "")
    if x.get("shop") or x.get("lot") or x.get("sealed") or not c or GRADED_COND.search(c) or x.get("grader"):
        return False
    return bool(GRADE.search(x.get("title") or ""))


def set_of(title):
    t = norm(title) + " "
    for name, code in SETS:
        if name in t:
            return code
    return ""


def card_number(title):
    m = NUM.search(title)
    if m:
        if m.group(1):
            return f"{m.group(1).lstrip('0').upper() or '0'}/{m.group(2).lstrip('0')}"
        if m.group(3):
            return f"{int(m.group(3))}/{m.group(4).upper()}-P"
        return f"{m.group(5).upper()}{int(m.group(6))}"
    if JPRX.search(title):
        m = JPNUM.search(title)
        if m:
            return f"No.{int(m.group(1))}"
    return ""


def name_word(title):
    words = [w.lower() for w in re.findall(r"[^\W\d_][^\W\d_'.]+", title) if w.lower() not in STOP and len(w) > 2]
    return words[0] if words else ""


def card_key(title):
    """Same card = same number + same set + same variant + same grade + same language + first name word.
    None when there's no card number (too vague to compare)."""
    n = card_number(title)
    if not n:
        return None
    var = "+".join(v for v, rx in VARIANTS if rx.search(title))
    if REPRINT.search(title):
        var = (var + "+reprint").strip("+")
    g = grade_of(title) or "raw?"
    return "|".join((n, set_of(title), var, g, lang_of(title), name_word(title)))


GST = 0.10        # 10% GST on items from overseas sellers up to A$1,000
GST_MAX = 1000


def landed_aud(it, p=None):
    """What it costs delivered to Australia: price + postage, plus any GST still to be added on overseas items.

    eBay's API already includes GST in overseas Buy It Now prices (checked against live listings 23 Dec 2026: the API
    figure is exactly 1.1 x the page price up to A$1,000), so only the postage still needs it. Auction bids and
    shop prices come without GST, so there it goes on the whole amount."""
    p = land_aud(it) if p is None else p
    if (it.get("country") or "AU") == "AU" or p <= 0:
        return p
    shop = str(it.get("id") or "").startswith("s-")
    if shop or "AUCTION" in (it.get("options") or []):
        return round(p * (1 + GST), 2) if p <= GST_MAX else p
    try:
        post = float(it.get("post") or 0) * FX.get(it.get("postCurrency") or it.get("currency") or "AUD", 0)
    except (TypeError, ValueError):
        post = 0.0
    return round(p + post * GST, 2) if p - post <= GST_MAX * (1 + GST) else p


def land_aud(it):
    """Price + postage in A$ (shops without a postage figure count as 0)."""
    try:
        p = float(it.get("price") or 0) * FX.get(it.get("currency") or "AUD", 0)
        post = float(it.get("post") or 0) * FX.get(it.get("postCurrency") or it.get("currency") or "AUD", 0)
    except (TypeError, ValueError):
        return 0.0
    return round(p + post, 2)

# ---------------------------------------------------------------- misspellings
# Common misspellings and romanised Japanese names (the ones queries.txt searches for), mapped to the English card
# name, so those listings can be matched to card values and to other copies of the same card.
_SPELL = {
    "charizard": "charzard charizzard charizad charazard charzad chairzard charizrd charizar lizardon rizadon",
    "blastoise": "blastiose blastoice blastois blastose blastios blastoies kamex kamekkusu",
    "venusaur": "venasaur venusuar venusour venasuar venusar venesaur fushigibana",
    "pokemon": "pokeman pokemom pokmon pokemn pokemen pokeomn pokemone",
    "pikachu": "pikachew pickachu pikchu pikacu picachu pikachue",
    "mewtwo": "mewto mewtoo mewtow mewtwoo mewtu myuutsu",
    "mew": "myuu", "gengar": "genger gengr gangar", "lugia": "luiga lugai lugea",
    "umbreon": "umbrion umbreeon umbrean blacky", "espeon": "espion esspeon espeeon eifie",
    "rayquaza": "rayquasa rayqauza rayquaze raquaza rayqaza rayquazza",
    "gyarados": "gyrados gyarodos garados", "dragonite": "dragonight dragnite dragonit kairyu kairyuu",
    "alakazam": "alakazan alakasam alakazm fuudin foodin", "gardevoir": "gardavoir gardevior gardevoire gardivoir",
    "sceptile": "sceptyle septile", "feraligatr": "feraligator feraligater ordile",
    "typhlosion": "typhlosian typhlossion bakphoon bakuphoon", "meganium": "meganuim",
    "tyranitar": "tyrannitar tyranitor bangiras", "houndoom": "houndoon hondoom", "suicune": "sucuine suicun",
    "raikou": "raikuo", "entei": "entie", "celebi": "celibi celebie", "jirachi": "jiarachi jirache", "deoxys": "deoxis",
    "latias": "latais", "latios": "latos", "scyther": "sycther scythr", "flareon": "flarion", "sylveon": "sylvion",
    "articuno": "artikuno articono", "zapdos": "zapados", "moltres": "moltress molters",
    "nidoqueen": "nidokuin", "ninetales": "kyukon kyuukon", "jynx": "rougela", "snorlax": "kabigon",
    "scizor": "hassam", "sneasel": "nyula", "blissey": "happinas", "octillery": "okutank",
    "expedition": "expidition expedtion expeditoin expediton", "aquapolis": "aquapolice aqupolis aquapollis aquopolis aquaplis",
    "skyridge": "skyrige skyrdge skyrigde skyrdige skiridge", "frontiers": "fronteirs fronters", "phantoms": "phantems phantum",
    "shadowless": "shadowles shaddowless shadowlees shadowlesss", "evolutions": "evolutons evoultions evolutoins",
    "collection": "colection", "japanese": "japanesse japenese japaneese jappanese",
}
_SPELL_MAP = {w: right for right, wrong in _SPELL.items() for w in wrong.split()}
_SPELL_RX = re.compile(r"(?<![a-z0-9])(" + "|".join(sorted(map(re.escape, _SPELL_MAP), key=len, reverse=True)) + r")(?![a-z0-9])", re.I)
_SPELL_EXTRA = [(re.compile(r"\bpsa ?1o\b", re.I), "PSA 10"), (re.compile(r"\bgem mnt\b|\bgem mnit\b", re.I), "gem mint"),
                (re.compile(r"\bdelta[- ]specie\b", re.I), "delta species")]


def fix_spelling(title):
    """Title with known misspellings / romanised Japanese names replaced by the English card name."""
    # "Neo 2 Promo" is the Premium File 2 card, not the (far dearer) holo from the Neo 2 set
    if title and not re.search(r"premium\s*file", title, re.I):
        title = re.sub(r"\bneo\s*([123])\s*promos?\b", r"Neo Premium File \1 Promo", title, flags=re.I)
    t = _SPELL_RX.sub(lambda m: _SPELL_MAP[m.group(1).lower()], title or "")
    for rx, right in _SPELL_EXTRA:
        t = rx.sub(right, t)
    return t
