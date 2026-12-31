#!/usr/bin/env python3
"""Photo check: does the card in the listing's photo match the card in its title?

Many listings now have auto-written titles, and they name the wrong version of a card: the regular M Charizard EX 13/108
sold as the full art 101/108, or a 30th Celebration reprint sold as the 2010 Gengar Prime. The photo is usually honest.
This compares the photo with TCGplayer's picture of every version of that Pokemon and says which one it really is.

  cheaper  the photo shows a cheaper version than the title claims   -> hidden on the finder, never a deal
  dearer   the photo shows a dearer version than the title or price  -> a find: listed in photocheck.md and the summary
  match    the photo shows the card in the title
  unsure   blurry, slab glare, stock art, back of card, or two versions look too alike to call

Which listings are checked (up to PHOTO_MAX a run, each photo once):
  1. deals that look too good: priced under 65% of the value of the card in the title
  2. titles that contradict themselves (the number belongs to another Pokemon, or the set doesn't have that number)
  3. Australian raw cards with a vague title (no card number), where a dearer version exists

Limits: it can't see 1st Edition stamps, reverse holo patterns, language, condition or fakes. "dearer" means look at the
photos yourself. Reads listings.json, tcg.json, tcg_names.json, values.json. Writes photocheck.json and photocheck.md.
Run with "--ids 123,456" to test chosen listings (nothing is saved except photocheck_test.json).
"""
import json, os, re, sys, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import cv2
import numpy as np

from ebay_search import aspects, get_item, token
from enrich import SKIP_CC, TcgPrices, Values, with_tcg
from feedlib import land_aud, lang_of, norm

HERE = os.path.dirname(os.path.abspath(__file__))
P = lambda f: os.path.join(HERE, f)
PHOTO_MAX = int(os.environ.get("PHOTO_MAX", "220"))
PHOTO_SECS = int(os.environ.get("PHOTO_SECS", "900"))
CALLS_MAX = int(os.environ.get("PHOTO_CALLS", "220"))    # eBay calls, only for listings whose photo address isn't saved yet
KEEP = 45                                               # days a result is remembered
MAX_REFS = 150
UA = {"User-Agent": "Mozilla/5.0 (personal collection price guide; github.com/Rainbowtcg/ebay-feed)"}
# Words the auto-written titles share. A hint for the queue order only, never proof.
AUTO_TITLE = re.compile(r"^(nintendo|wizards of the coast|the pok[eé]mon company|creatures)\b.*pok[eé]mon|^pok[eé]mon tcg\b", re.I)
GENERIC = set("""pokemon card cards holo rare promo japanese english the of and ex gx vmax vstar full art secret reverse prime star
 lv.x lvx delta species radiant collection shiny gold cosmos stamped league staff special illustration ultra mega team prerelease
 cracked ice error exclusive jumbo set reprint alternate alt trainer energy sheet deck box pack first edition unlimited
 metal championship championships world worlds holofoil non pattern master ball poke with build bear""".split())
NUM = re.compile(r"\b([A-Z]{0,3}\d{1,3}[a-z]?)\s*/\s*([A-Z]{0,3}\d{1,3}|[A-Z]{1,4}-?P)\b", re.I)
PROMO = re.compile(r"\b(SWSH|SVP?|MEP|SM|XY|BW|HGSS|DP)[\s#-]*0*\d{1,3}\b|\bRC\d|\b(TG|GG|SV)\d+/|\bno\.?\s*\d|#\s*\d", re.I)   # has a card number, just not x/y
SLAB = re.compile(r"\b(PSA|CGC|BGS|SGC|TAG|ACE|CGA|OCE|graded)(?=\d|\b)", re.I)
SIDE_SET = re.compile(r"classic collection|celebration|world championship|prize pack|miscellaneous|deck exclusive|trick or trade|tcg classic", re.I)


def load(f, d):
    try:
        return json.load(open(P(f), encoding="utf-8"))
    except Exception:
        return d


try:
    NAMES = {w.strip() for w in open(P("pokemon_names.txt"), encoding="utf-8")} - {""}
except Exception:
    NAMES = set()


def plain(s):
    return re.sub(r"['\u2019`]", "", norm(s).lower())


def words_of(name):
    """The Pokemon a card shows (tag team cards have more than one)."""
    return [w for w in re.findall(r"[a-z]{3,}", plain(name)) if w in NAMES]


def nk(n):
    n = str(n).upper().replace(" ", "")
    m = re.match(r"^([A-Z]*)0*(\d+[A-Z]?)/([A-Z]*)0*(\d+)$", n)
    return "".join(m.groups()[:2]) + "/" + "".join(m.groups()[2:]) if m else re.sub(r"^0+", "", n)


class Cards:
    """Every TCGplayer card: product id, number, name, language, set (where known) and raw price range in A$."""

    def __init__(self):
        price, sets = {}, {}
        for num, name, gset, sub, usd, aud, lang, pid in load("tcg.json", {}).get("cards", []):
            price.setdefault(pid, []).append(aud)
            sets[pid] = gset
        self.by_word, self.by_num, self.c = {}, {}, {}
        for key, g in load("tcg_names.json", {"groups": {}})["groups"].items():
            lang = "JP" if key.startswith("85:") else "EN"
            gname = next((sets[int(p)] for p in g["names"] if int(p) in sets), "")
            for p, (num, name) in g["names"].items():
                p = int(p)
                ws = words_of(name)
                if not ws or re.search(r"\b(jumbo|oversized|code card)\b", name, re.I):
                    continue
                pr = price.get(p) or [3]      # under US$3 isn't in tcg.json
                self.c[p] = {"id": p, "num": nk(num), "name": name, "lang": lang, "set": gname, "lo": min(pr), "hi": max(pr), "w": ws}
                for w in set(ws):
                    self.by_word.setdefault(w, []).append(p)
                self.by_num.setdefault((lang, nk(num)), []).append(p)

    def subject(self, title):
        """The Pokemon the title is about (the first one it names)."""
        ws = [w for w in re.findall(r"[a-z]{3,}", plain(title)) if w in self.by_word]
        return ws[0] if ws else None

    def claimed(self, title, lang, word):
        nums = {nk(f"{a}/{b}") for a, b in NUM.findall(title)}
        ids = [p for n in nums for p in self.by_num.get((lang, n), []) if word in self.c[p]["w"]]
        if len(ids) > 1:          # same number in two sets (originals and reprints): the set the title names, else no reprint
            tl = norm(title).lower()
            named = [p for p in ids if self.setname(p) and self.setname(p) in tl]
            ids = named or [p for p in ids if not SIDE_SET.search(self.c[p]["set"])] or ids
        return ids, nums

    def setname(self, p):
        s = re.sub(r"^[a-z0-9 &]+[:\-]\s*", "", self.c[p]["set"].lower())
        return norm(s).lower().strip()

    def cheapest(self, near, title):
        """(cheapest version the listing could be, words that mark the dearer one or ""). A small print like WINNER or STAFF is
        easily misread from a photo, so unless the title says it, the plain card with the same set, number and Pokemon counts too."""
        said = set(re.findall(r"[a-z]{3,}", plain(title)))
        words = lambda p: [w for w in re.findall(r"[a-z]{3,}", plain(self.c[p]["name"])) if w not in ("the", "and")]
        s, pool = self.c[near[0]], {}
        for p in near:
            mine = words(p)
            pool.setdefault(p, "")
            for q in self.by_num.get((self.c[p]["lang"], self.c[p]["num"]), []):
                if q == p or self.c[q]["set"] != self.c[p]["set"] or sorted(self.c[q]["w"]) != sorted(self.c[p]["w"]):
                    continue
                extra = [w for w in mine if w not in words(q)]
                key = {"staff", "winner"} & set(extra) or set(extra) - {"pokemon", "promo", "holo", "card", "world", "championships"}
                if extra and not said & key and self.c[q]["lo"] < self.c[p]["lo"]:
                    pool[q] = " ".join(extra)
        best = min(pool, key=lambda p: self.c[p]["lo"])
        return best, pool[best]

    def conflict(self, title, lang, word):
        """Why a title contradicts itself, or ''. Only for x/y numbers the card list knows."""
        ids, nums = self.claimed(title, lang, word)
        if ids or not nums or lang != "EN":
            return ""
        for n in nums:
            others = self.by_num.get((lang, n), [])
            if others and not any(w in plain(title) for q in others for w in self.c[q]["w"]):
                return f"{n} is {self.c[others[0]]['name']}, not {word.title()}"
        return ""


# ---------- pictures ----------
def fetch(url, tries=2):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25) as r:
                a = np.frombuffer(r.read(), np.uint8)
            return cv2.imdecode(a, cv2.IMREAD_COLOR)
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                return None
        except Exception:
            pass
        time.sleep(1 + i)
    return None


SIFT = cv2.SIFT_create(1500)
REFS = {}


def shrink(im, side):
    s = side / max(im.shape[:2])
    return cv2.resize(im, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else im


def feats(im):
    k, d = SIFT.detectAndCompute(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY), None)
    if d is None or len(k) < 12:
        return None
    d = np.sqrt(d / (d.sum(1, keepdims=True) + 1e-7)).astype(np.float32)      # RootSIFT
    return np.float32([p.pt for p in k]), d


def ref(pid):
    if pid not in REFS:
        im = None
        for u in (f"https://tcgplayer-cdn.tcgplayer.com/product/{pid}_in_1000x1000.jpg", f"https://tcgplayer-cdn.tcgplayer.com/product/{pid}_400w.jpg"):
            im = fetch(u)
            if im is not None:
                break
        if im is not None:
            im = cv2.resize(im, (400, 558), interpolation=cv2.INTER_AREA)
            f = feats(im)
            im = (im, f) if f else None
        REFS[pid] = im
    return REFS[pid]


def match(photo_f, r):
    """(points that agree, homography from the reference to the photo)."""
    (pa, da), (pb, db) = r[1], photo_f
    m = cv2.BFMatcher(cv2.NORM_L2).knnMatch(da, db, k=2)
    good = [a for a, *b in m if b and a.distance < 0.78 * b[0].distance]
    if len(good) < 10:
        return 0, None
    H, mask = cv2.findHomography(pa[[g.queryIdx for g in good]], pb[[g.trainIdx for g in good]], cv2.RANSAC, 6.0)
    if H is None:
        return 0, None
    q = cv2.perspectiveTransform(np.float32([[[0, 0], [400, 0], [400, 558], [0, 558]]]), H)[0]
    if not cv2.isContourConvex(q.astype(np.int32)) or cv2.contourArea(q) < 9000:
        return 0, None
    return int(mask.sum()), H


def same_art(ref_a, ref_b):
    n, _ = match(ref_b[1], ref_a)
    return n >= 60


def tell_apart(photo, H, a, b):
    """Two versions share the art: look only where the two reference pictures differ (stamps, borders, numbers) and
    return which one the photo agrees with there. >0 means a, <0 means b, near 0 means can't tell."""
    n, Hab = match(b[1], a)
    if Hab is None:
        return 0.0
    A = a[0]
    B = cv2.warpPerspective(b[0], np.linalg.inv(Hab), (400, 558))
    X = cv2.warpPerspective(photo, np.linalg.inv(H), (400, 558), flags=cv2.INTER_AREA)
    g = lambda im: cv2.GaussianBlur(im, (0, 0), 2.5).astype(np.float32)
    A, B, X = g(A), g(B), g(X)
    box = np.zeros((558, 400), bool)
    box[8:-8, 8:-8] = True
    # fit the photo's light and colour to each reference first, so a dark photo isn't "different"
    def fit(R):
        out = np.zeros_like(X)
        for c in range(3):
            s, o = np.polyfit(X[..., c][box][::7], R[..., c][box][::7], 1)
            out[..., c] = X[..., c] * s + o
        return np.abs(out - R).mean(2)
    diff = np.abs(A - B).mean(2)
    mask = box & (diff > max(28, np.percentile(diff[box], 92)))
    if mask.sum() < 500:
        return 0.0
    ea, eb = fit(A)[mask].mean(), fit(B)[mask].mean()
    return float((eb - ea) / (ea + eb + 1e-6))


def check(photo, title, C, lang, word, claimed):
    """{"shown": pid, "n": agreeing points, ...} for the card in the photo, or None."""
    photo = shrink(photo, 1100)
    pf = feats(photo)
    if not pf:
        return None
    num_of = {C.c[p]["num"] for p in claimed}
    pool = sorted((p for p in C.by_word[word]), key=lambda p: (p not in claimed, C.c[p]["num"] not in num_of,
                                                              C.c[p]["lang"] != lang, -C.c[p]["hi"]))[:MAX_REFS]
    with ThreadPoolExecutor(12) as ex:
        list(ex.map(ref, pool))
    res = []
    for p in pool:
        if REFS.get(p):
            n, H = match(pf, REFS[p])
            if n >= 14:
                res.append((n, p, H))
    if not res:
        return None
    res.sort(key=lambda r: -r[0])
    n0, best, H0 = res[0]
    if n0 < 28:
        return None
    # versions with the same art score alike: settle them where their pictures differ
    margin, note, twins = 1.0, "", []
    for n, p, H in res[1:12]:
        if n < 0.45 * n0 or not same_art(REFS[best], REFS[p]):
            continue
        s = tell_apart(photo, H0, REFS[best], REFS[p])
        twins.append((p, n, round(s, 3)))
        if s < -0.08:
            best, n0, H0, margin = p, n, H, -s
            note = "told apart by the printed differences"
        else:
            margin = min(margin, abs(s))
    other = max([n for n, p, _ in res if p != best and p not in [t[0] for t in twins]] or [0])
    sure = n0 >= 28 and n0 >= 1.5 * other and (not twins or margin >= 0.06)
    alike = [p for p, _, s in twins if abs(s) < 0.06 and p != best]
    return {"shown": best, "n": n0, "next": other, "sure": sure, "alike": alike, "twins": twins[:5],
            "claimed_n": max([n for n, p, _ in res if p in claimed] or [0]), "note": note}


def judge(r, C, claimed, landed, raw, lang="EN", title=""):
    """(verdict, short reason)"""
    if not r:
        return "unsure", ""
    s = C.c[r["shown"]]
    label = f"{s['name']} {s['num']}".strip()
    ok = set(claimed)
    if r["shown"] in ok or any(C.c[p]["num"] == s["num"] and C.c[p]["set"] == s["set"] for p in ok):
        return "match", ""
    # the title already has the right promo code or number (DP33, XY80): priced low, not mislabelled
    code = re.match(r"^([A-Z]*)0*(\d+)", s["num"])
    if not claimed and code and re.search(rf"(?<![A-Za-z0-9]){code.group(1)}[\s#-]*0*{code.group(2)}(?!\d)", title, re.I):
        return "match", ""
    same = lambda p: C.c[p]["num"] == s["num"] and set(C.c[p]["w"]) == set(s["w"])
    if any(same(p) and C.c[p]["lang"] != s["lang"] for p in ok):
        return "match", ""               # the Japanese or English twin of the same card
    if not r["sure"]:
        return "unsure", f"looks like {label}"
    # versions the photo can't clearly rule out: judge by the least flattering of them
    near = [r["shown"]] + [p for p, _, m in r["twins"] if abs(m) < 0.15 and p != r["shown"]]
    lo, hi = min(C.c[p]["lo"] for p in near), max(C.c[p]["hi"] for p in near)
    if any(p in ok or any(same(q) and C.c[q]["num"] == C.c[p]["num"] for q in ok) for p in near[1:]):
        return "unsure", f"could be {label}"
    foreign = s["lang"] != lang or bool(SIDE_SET.search(s["set"])) and not (claimed and hi < max(C.c[p]["hi"] for p in ok))          # art shared across languages: prices don't carry over
    if claimed:
        if any(p in ok for p in r["alike"]):
            return "unsure", f"could be {label}"
        c = max(C.c[p]["hi"] for p in ok)
        if hi <= 0.7 * c and not foreign:
            return "cheaper", label
        if lo >= 1.4 * c and lo >= 20 and landed and lo >= 1.3 * landed and raw and not foreign:
            return "dearer", label
        return "other", label
    if raw and landed and lo >= 1.35 * landed and lo >= 25 and not foreign:
        return "dearer", label
    return "other", label


# ---------- which listings ----------
def queue(L, C, V, T, seen):
    out = []
    for x in L.get("items", []):
        i, t = str(x.get("id")), x.get("title", "")
        if i in seen or x.get("lot") or x.get("bulk") or x.get("sealed") or x.get("var") or x.get("country") in SKIP_CC:
            continue
        if str(x.get("flag") or "").startswith(("damage", "reprint", "grader")):
            continue
        lang = lang_of(t)
        word = C.subject(t) if lang in ("EN", "JP") else None
        p = land_aud(x)
        if not word or not p:
            continue
        auc, raw = "AUCTION" in (x.get("options") or []), not SLAB.search(t)
        auto = 1 if AUTO_TITLE.search(t) else 0
        val = with_tcg(V.find(t, x.get("nm") == 1), t, x.get("nm") == 1, T)
        claimed, nums = C.claimed(t, lang, word)
        why = C.conflict(t, lang, word)
        if val and val[2] >= 50 and p <= 0.65 * val[2] and not auc:
            out.append((0, p / val[2], x, lang, word, "under value"))
        elif why and p <= 600:
            out.append((1, -auto, x, lang, word, "title: " + why))
        elif raw and lang == "EN" and not nums and not PROMO.search(t) and x.get("country") in ("AU", "NZ") and 8 <= p <= 250:
            top = max(C.c[q]["lo"] for q in C.by_word[word])
            if top >= 3 * p:
                out.append((2, -auto - min(top / p, 60) / 100, x, lang, word, "vague title"))
    out.sort(key=lambda r: (r[0], r[1]))
    # share the run between the three kinds so one can't crowd the others out
    a, b, c = ([r for r in out if r[0] == k] for k in (0, 1, 2))
    n = PHOTO_MAX
    pick = a[:n // 2] + b[:n // 4]
    pick += c[:n - len(pick)]
    # take turns between the kinds, so a run that hits its time limit has still read some of each
    turn = {}
    order = []
    for r in pick:
        turn[r[0]] = turn.get(r[0], 0) + 1
        order.append((turn[r[0]], r[0], r))
    return [r for *_, r in sorted(order, key=lambda q: q[:2])], (len(a), len(b), len(c))


def main():
    t0 = time.time()
    test = sys.argv[sys.argv.index("--ids") + 1].split(",") if "--ids" in sys.argv else None
    L = load("listings.json", {"items": []})
    C, V, T = Cards(), Values(load("values.json", {"cards": []}).get("cards", [])), TcgPrices(load("tcg.json", {}))
    old = load("photocheck.json", {}).get("items", {})
    today = datetime.now(timezone.utc).date()
    live = {str(x.get("id")) for x in L["items"]}
    old = {i: r for i, r in old.items() if i in live and r.get("day", "") >= str(today - timedelta(days=KEEP))}
    if test:
        by = {str(x["id"]): x for x in L["items"]}
        Q = []
        for i in test:
            x = by.get(i)
            if x:
                Q.append((9, 0, x, lang_of(x["title"]), C.subject(x["title"]), "test"))
        size = (len(Q), 0, 0)
    else:
        Q, size = queue(L, C, V, T, old)
    tok, calls = None, 0
    try:
        tok = token(os.environ["EBAY_CLIENT_ID"], os.environ["EBAY_CLIENT_SECRET"])
    except Exception as e:
        print("photocheck: no eBay token:", e, file=sys.stderr)
    new = {}
    for _, _, x, lang, word, why in Q:
        if time.time() - t0 > PHOTO_SECS:
            break
        i, t = str(x["id"]), x["title"]
        urls, det = ([f"https://i.ebayimg.com/images/g/{x['img']}/s-l1600.jpg"] if x.get("img") else []), {}
        if not urls:
            if not tok or calls >= CALLS_MAX:
                continue
            try:
                calls += 1
                it = get_item(tok, i)
            except Exception:
                continue
            urls = [u.get("imageUrl") for u in [it.get("image") or {}] + (it.get("additionalImages") or [])[:2] if u.get("imageUrl")]
            urls = [re.sub(r"/s-l\d+\.", "/s-l1600.", u) for u in urls]
            a = aspects(it)
            det = {k: a[k] for k in ("set", "card number", "card name", "features") if a.get(k)}
        claimed, _ = C.claimed(t, lang, word) if word else ([], set())
        r = None
        for u in urls[:3]:
            im = fetch(u)
            if im is None:
                continue
            r = check(im, t, C, lang, word, claimed) if word else None
            if r and r["sure"]:
                break
        p = land_aud(x)
        verdict, label = judge(r, C, claimed, p, not SLAB.search(t), lang, t)
        s = C.c.get((r or {}).get("shown"))
        rec = {"day": str(today), "v": verdict, "why": why, "p": p}
        if s:
            rec.update(shows=f"{s['name']} {s['num']}", set=s["set"], lo=s["lo"], hi=s["hi"], pid=s["id"], n=r["n"], next=r["next"], cn=r["claimed_n"])
        if claimed:
            rec["title_hi"] = max(C.c[q]["hi"] for q in claimed)
        if test or os.environ.get("PHOTO_DEBUG"):
            rec.update(title=t, details=det, claimed=[(C.c[q]["name"], C.c[q]["num"], C.c[q]["set"]) for q in claimed][:4],
                       twins=[(C.c[q]["name"], C.c[q]["num"], C.c[q]["set"], n, s_) for q, n, s_ in (r or {}).get("twins", [])])
        new[i] = rec
        print(f"{verdict:8} {i} A${p:.0f} | {t[:62]} | {rec.get('shows', '-')} ({rec.get('set', '')}) n={rec.get('n')}/{rec.get('next')} | {why}", flush=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M+00:00")
    if test:
        json.dump(new, open(P("photocheck_test.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        return
    old.update(new)
    json.dump({"generated": stamp, "waiting": size, "items": old}, open(P("photocheck.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    write_md(L, old, stamp, len(new), size)
    print(f"photocheck: {len(new)} photos read, {calls} eBay calls, {time.time() - t0:.0f}s; queue {size}")


def write_md(L, R, stamp, n, size):
    by = {str(x["id"]): x for x in L["items"]}
    rows = lambda v: sorted(((r, by[i]) for i, r in R.items() if r["v"] == v and i in by), key=lambda q: -(q[0].get("lo", 0) / max(q[0].get("p") or 1, 1)))
    md = [f"# Photo check {stamp[:10]}", f"{n} photos read this run, {len(R)} on file. Compares each listing's photo with every version of that card.",
          "It can't see 1st Edition stamps, reverse holo, condition or fakes, so open the photos before buying.", ""]
    d, c = rows("dearer"), rows("cheaper")
    md.append(f"## Photo shows a dearer card than the title or price: {len(d)}")
    for r, x in d:
        md.append(f"- **A${r['p']:.0f}** [{x['title'][:90]}]({x['url']}) · photo looks like **{r['shows']}** ({r['set']}), raw about A${r['lo']} · {x.get('country')}, {x.get('seller')}")
    md += ["", f"## Photo shows a cheaper card than the title: {len(c)} (hidden on the finder)"]
    for r, x in sorted(c, key=lambda q: -q[0].get("title_hi", 0)):
        md.append(f"- A${r['p']:.0f} [{x['title'][:90]}]({x['url']}) · photo looks like {r['shows']} ({r['set']}), raw about A${r['hi']}, not A${r.get('title_hi', 0)}")
    open(P("photocheck.md"), "w", encoding="utf-8").write("\n".join(md) + "\n")


if __name__ == "__main__":
    main()
