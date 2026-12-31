"""Cards with no sold price on file, compared with other live copies of the same card.

More than half of the listings have no sold price (PriceCharting has refused most lookups since mid-December 2026), so they
used to be skipped in silence. This finds the ones well under every other copy a buyer in Australia could choose.
Asking prices are NOT values: these are leads to check against sold prices, never "buys", and they carry no fair price.

Strict on purpose. Two listings are the same card only when language, number, Pokemon name, grade, 1st Edition, reverse/mirror,
no-symbol and promo/deck/vending wording all agree. Japanese cards numbered by Pokedex number (No.025) must also name the same set.
"""
import re

from enrich import FIRST, MODERN, NOSYM, ODD, REV, SLAB, SV_MEP, Values, pre_of
from feedlib import fix_spelling, grade_of, lang_of, norm, set_of

UNDER, MIN_SAVE, MIN_PRICE, FLOOR = 0.75, 25, 30, 0.35   # 25% and A$25 under; under 35% of the rest is nearly always another card
SELLERS = 2                                             # other sellers needed
HOME = ("AU", "NZ", "JP")
SMALL = re.compile(r"\b(gl|gx|ex|v|vmax|vstar|lv\.?\s*x|prime|legend|break|star|delta|full art|secret|sr|ur|hr|csr|chr|sar|ar)\b|δ", re.I)
NONHOLO = re.compile(r"non[- ]?holo", re.I)
QUAL = re.compile(r"pristine|black\s*label", re.I)
BAD = re.compile(r"\bset of\b|\bpair\b|\bx\s?[2-9]\b|\b[2-9]\s?x\b|signed|\bauto(graph)?\b|\berror\b|miscut|misprint|crimp|swirl|proxy|"
                 r"cracked (case|slab)|damaged? (case|slab)|case damage|\bOC\b|\bMK\b|\(ST\)|staff|sealed|start deck 100|/742\b", re.I)


def key(title, grade):
    """What makes two listings the same card in the same grade, or None when the title doesn't say enough."""
    from values_grow import name_of
    t = fix_spelling(title)
    lang, nums = lang_of(t), Values.nums(t)
    if not grade or grade == "graded?" or lang not in ("EN", "JP") or len(nums) != 1 or BAD.search(t) or MODERN.search(t) or SV_MEP.search(t):
        return None
    c = name_of(t)
    if not c or c.get("other"):
        return None
    num, code = next(iter(nums)), set_of(t) or ""
    if num.startswith("No.") and not code:
        return None
    # the first long name word is the Pokemon; owner words (Rocket's, Dark...) are in pre_of
    own = pre_of(t)
    name = [w for w in c["name"] if len(w) >= 3 and w.replace("'", "") not in {o.replace("'", "") for o in own} and not SMALL.fullmatch(w)]
    if not name:
        return None
    # "Bonds End of Time 1st" and "Pt2" are the same set: the set only splits cards whose number repeats across sets
    marks = sorted({re.sub(r"[\s.]+", "", m if isinstance(m, str) else m[0]).lower() for m in SMALL.findall(t)} - {"", "star"} & {"gl", "gx", "ex", "v", "vmax", "vstar", "lvx", "prime", "break"})
    return "|".join([lang, num, code if num.startswith("No.") else "", name[0], "+".join(sorted(own)), "+".join(marks),
                     "1st" if FIRST.search(t) else "", "rev" if REV.search(t) else "", "nosym" if NOSYM.search(t) else "",
                     "+".join(sorted({m.lower() for m in ODD.findall(t)})) if num.startswith("No.") else "",
                     "nonholo" if NONHOLO.search(t) and num.startswith("No.") else "",
                     grade + (" " + QUAL.search(t).group(0).lower() if grade.endswith(" 10") and QUAL.search(t) else "")])


def judge(pl, seller, others, code=""):
    """(cheapest other copy, number of other sellers) when this price is a real gap, else None.
    others: [[delivered, seller, id, set code]]"""
    o = sorted(x for x in others if x[1].lower() != seller.lower() and not (code and x[3] and x[3] != code))
    n = len({x[1].lower() for x in o})
    if n < SELLERS or pl < MIN_PRICE:
        return None
    a = o[0][0]
    return (o[0], n) if FLOOR * a <= pl <= UNDER * a and a - pl >= MIN_SAVE else None


def find(rows):
    """rows: bestbuys' listings. ([leads, cheapest against the rest first], asks for fresh.py: {key: [[delivered, seller, id, set code]]})"""
    by = {}
    for r in rows:
        if r.get("v") or r["shop"] or r["auc"] or r["flag"] or r["modern"] or r["cc"] not in HOME or r["x"].get("lot") or r["x"].get("sealed") or r["x"].get("var"):
            continue
        g = grade_of(r["t"]) or ("Raw" if r["x"].get("nm") == 1 else "")
        if g == "Raw" and (r["x"].get("nm") != 1 or SLAB.search(r["t"]) or PLAYED(r)):
            continue
        k = key(r["t"], g)
        if k:
            by.setdefault(k, []).append((r, g, set_of(r["t"]) or ""))
    leads, asks = [], {}
    for k, L in by.items():
        al = [[round(r["pl"]), r["seller"], r["id"], code] for r, _, code in L]
        if len({a[1].lower() for a in al}) >= SELLERS:
            asks[k] = sorted(al)[:6]
        if len(al) <= SELLERS:
            continue
        r, g, code = min(L, key=lambda z: z[0]["pl"])
        hit = judge(r["pl"], r["seller"], al, code)
        if hit:
            r.update(g=g, np=hit, others=[a for a in al if not (code and a[3] and a[3] != code)])
            leads.append(r)
    leads.sort(key=lambda r: r["pl"] / r["np"][0][0])
    return leads, asks


def PLAYED(r):
    from bestbuys import PLAYED_CC
    from enrich import PLAYED_T
    return PLAYED_CC.search(r["cond"] or "") or PLAYED_T.search(re.sub(r"\bHP\s?\d+|\d+\s?HP\b", "", r["t"])) or re.search(r"\bv?lp\b", r["t"], re.I)


def words(title):
    """eBay search words for the Sold link: name and number as sellers write it."""
    from values_grow import name_of
    n, c = next(iter(Values.nums(fix_spelling(title))), ""), name_of(fix_spelling(title)) or {"name": []}
    nm = " ".join(c["name"][:3])
    if n.startswith("No."):
        return f"{nm} ({n[3:]},{n[3:].zfill(3)}) japanese"
    a, _, b = n.partition("/")
    return f"{nm} ({n},{a.zfill(3)}/{b})" if a.isdigit() and len(a) < 3 else f"{nm} {n}"


def entry(title, pl, hit, **k):
    o, n = hit
    return dict(k, t=title[:120], pl=round(pl), next=o[0], n=n, sw=words(title), tier=3,
                pro=[f"{round(100 * (1 - pl / o[0]))}% under the next-cheapest of {n} other sellers (A${o[0]:,})"],
                con=["no sold price on file: check sold copies first, because asking prices often run high"] + (k.get("con") or []))
