#!/usr/bin/env python3
"""Names a card from its photo alone, for listings whose titles don't say which card it is.

  1. A library of picture fingerprints (SIFT) for about 11,000 older cards worth US$3 or more, made from TCGplayer's pictures.
     It is kept in GitHub's cache (photolib/), not in the repo, and only new cards are fetched after the first run.
  2. The photo's fingerprints vote for the cards they look like; the best few must then line up with the photo as a flat card.
  3. photocheck.py compares every version of that Pokemon, cheap reprints included, to settle which printing it is.

Trained eyes still beat it: it can't see language, 1st Edition stamps, reverse holo, condition or fakes.
Run with --test to measure it on listings whose titles already say what the card is (writes photoname_test.json / .md).
"""
import json, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

import photocheck as pc

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "photolib", "lib.npz")
MODERN_SET = re.compile(r"^(ME|SV|SWSH|M\d|M-P|S\d|s[A-Z]|SM|MEP|SVP|MC|CL|SI)\w*\+?\s*[:\-]|sword|shield|scarlet|violet|mega evolution|celebration|classic|"
                        r"world championship|championship|prize pack|trick or trade|battle academy|first battle|mcdonald|burger|jumbo|miscellaneous|professor|"
                        r"countdown|first partner|start deck|shining fates|champion's path|pokemon go$", re.I)
PTS = 200
FAST = cv2.SIFT_create(PTS)
MIN_N, MIN_RATIO = 28, 1.8       # points that agree, and how far ahead of the next Pokemon (set from the test)


def wanted(C):
    """Cards in the library: hunted eras at US$3+, plus dearer Sun & Moon cards."""
    price = {}
    for num, name, gset, sub, usd, aud, lang, pid in pc.load("tcg.json", {}).get("cards", []):
        if pid in C.c and (not MODERN_SET.search(gset) or (re.match(r"SM", gset) and usd >= 40)):
            price[pid] = max(price.get(pid, 0), usd)
    return sorted(price)


def pack(d):
    return np.clip(d * 512, 0, 255).astype(np.uint8)


def one(pid):
    im = pc.fetch(f"https://tcgplayer-cdn.tcgplayer.com/product/{pid}_400w.jpg", tries=2)
    if im is None:
        return pid, None
    im = cv2.resize(im, (400, 558), interpolation=cv2.INTER_AREA)
    k, d = FASTS().detectAndCompute(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY), None)
    if d is None or len(k) < 25:
        return pid, None
    d = np.sqrt(d / (d.sum(1, keepdims=True) + 1e-7))
    return pid, (np.float32([p.pt for p in k])[:PTS], pack(d)[:PTS])


def FASTS():
    return cv2.SIFT_create(PTS)


class Lib:
    def __init__(self, C, secs=1500):
        t0 = time.time()
        have = {}
        try:
            z = np.load(LIB)
            o = z["off"]
            for i, p in enumerate(z["pid"]):
                have[int(p)] = (z["pts"][o[i]:o[i + 1]], z["desc"][o[i]:o[i + 1]]) if i == -1 else (o[i], o[i + 1])
            P_, D_ = z["pts"], z["desc"]
            have = {p: (P_[a:b], D_[a:b]) for p, (a, b) in have.items()}
        except Exception as e:
            print("photoname: no saved library:", str(e)[:80])
        need = [p for p in wanted(C) if p not in have]
        n0 = len(have)
        with ThreadPoolExecutor(8) as ex:
            for i in range(0, len(need), 200):
                if time.time() - t0 > secs:
                    break
                for p, r in ex.map(one, need[i:i + 200]):
                    if r:
                        have[p] = r
        self.pid = sorted(have)
        self.f = have
        off = np.cumsum([0] + [len(have[p][0]) for p in self.pid])
        self.owner = np.repeat(np.arange(len(self.pid)), np.diff(off))
        if len(have) > n0:
            os.makedirs(os.path.dirname(LIB), exist_ok=True)
            np.savez(LIB, pid=np.array(self.pid), off=off, pts=np.concatenate([have[p][0] for p in self.pid]), desc=np.concatenate([have[p][1] for p in self.pid]))
        import faiss
        X = np.concatenate([have[p][1] for p in self.pid]).astype(np.float32)
        nl = 2048
        self.ix = faiss.IndexIVFScalarQuantizer(faiss.IndexFlatL2(128), 128, nl, faiss.ScalarQuantizer.QT_8bit)
        rng = np.random.default_rng(1)
        self.ix.train(X[rng.choice(len(X), min(len(X), 120000), replace=False)])
        self.ix.add(X)
        self.ix.nprobe = 24
        self.C = C
        print(f"photoname: library of {len(self.pid)} cards ({len(have) - n0} new, {len(need)} asked for), {time.time() - t0:.0f}s", flush=True)

    def near(self, photo_f, k=12, top=30):
        """Cards the photo's fingerprints vote for (each vote counts by how much closer it is than the 12th-closest)."""
        d, i = self.ix.search(pack(photo_f[1]).astype(np.float32), k)
        w = np.maximum(0, d[:, -1:] - d)
        s = np.zeros(len(self.pid))
        ok = i >= 0
        np.add.at(s, self.owner[i[ok]], w[ok])
        return [self.pid[j] for j in np.argsort(-s)[:top] if s[j] > 0]

    def name(self, photo):
        """{"word", "n", "next", "pid", "sure"} for the Pokemon in the photo, or None."""
        photo = pc.shrink(photo, 1100)
        pf = pc.feats(photo)
        if not pf:
            return None
        res = []
        for p in self.near(pf):
            pts, d = self.f[p]
            n, H = pc.match(pf, (None, (pts, (d.astype(np.float32) / 512))))
            if n:
                res.append((n, p))
        if not res:
            return None
        res.sort(reverse=True)
        n, p = res[0]
        ws = set(self.C.c[p]["w"])
        nxt = max([m for m, q in res if not ws & set(self.C.c[q]["w"])] or [0])
        return {"word": self.C.c[p]["w"][0], "words": sorted(ws), "n": n, "next": nxt, "pid": p, "sure": n >= MIN_N and n >= MIN_RATIO * max(nxt, 10)}


def test():
    import ebay_search as es
    from enrich import lang_of
    C = pc.Cards()
    lib = Lib(C)
    tok = es.token(os.environ["EBAY_CLIENT_ID"], os.environ["EBAY_CLIENT_SECRET"])
    Q = [("pokemon holo (wotc,1999,2000,2001,2002,2003)", 1), ("pokemon (neo,\"gym heroes\",\"gym challenge\",\"team rocket\",jungle,fossil)", 1),
         ("pokemon ex (2003,2004,2005,2006,2007) holo", 1), ("pokemon (platinum,arceus,stormfront,triumphant,undaunted,unleashed)", 1),
         ("pokemon (\"plasma storm\",\"boundaries crossed\",flashfire,\"phantom forces\",\"primal clash\")", 1),
         ("pokemon (expedition,aquapolis,skyridge)", 1), ("pokemon japanese (xy,bw) (1st,holo)", 1),
         ("pokemon (\"surging sparks\",\"destined rivals\",\"prismatic evolutions\",\"twilight masquerade\")", 0)]
    old, neg = [], []
    seen = set()
    for q, k in Q:
        for off in ((0, 200) if k else (0,)):
            try:
                res = es.search(tok, q, "AU", offset=off, sort="newlyListed")
            except Exception as e:
                print("search failed", q, e)
                continue
            for it in res.get("itemSummaries") or []:
                t, i = it.get("title") or "", it.get("legacyItemId")
                u = (it.get("image") or {}).get("imageUrl") or ""
                if not i or i in seen or not u or pc.SLAB.search(t) or es.JUNK.search(t) or es.reprint_hit(t) or it.get("itemGroupHref"):
                    continue
                seen.add(i)
                lang = lang_of(t)
                word = C.subject(t) if lang in ("EN", "JP") else None
                if not word:
                    continue
                ids, _ = C.claimed(t, lang, word)
                if not ids:
                    continue
                r = {"id": i, "t": t[:110], "u": re.sub(r"/s-l\d+\.", "/s-l1600.", u), "ids": ids, "lang": lang, "seller": (it.get("seller") or {}).get("username")}
                (old if k and not all(MODERN_SET.search(C.c[p]["set"]) for p in ids) else neg if not k else []).append(r)
    # no more than 6 from one seller, so one shop's photo style doesn't decide the result
    def spread(rs, n):
        by, out = {}, []
        for r in sorted(rs, key=lambda r: r["id"][::-1]):
            by[r["seller"]] = by.get(r["seller"], 0) + 1
            if by[r["seller"]] <= 6:
                out.append(r)
        return out[:n]
    old, neg = spread(old, 420), spread(neg, 120)
    print(len(old), "older cards,", len(neg), "modern cards not in the library")
    libset = set(lib.pid)
    t0 = time.time()
    done = []
    for kind, rs in (("old", old), ("neg", neg)):
        for r in rs:
            if time.time() - t0 > 1500:
                break
            im = pc.fetch(r["u"])
            if im is None:
                continue
            g = lib.name(im)
            truth = {w for p in r["ids"] for w in C.c[p]["w"]}
            rec = {k: r[k] for k in ("id", "t", "u", "lang")}
            rec.update(kind=kind, inlib=any(p in libset for p in r["ids"]), truth=sorted(truth), hi=max(C.c[p]["hi"] for p in r["ids"]))
            if g:
                rec.update(word=g["word"], n=g["n"], next=g["next"], sure=bool(g["sure"]), ok=bool(set(g["words"]) & truth), guess=f"{C.c[g['pid']]['name']} {C.c[g['pid']]['num']} {C.c[g['pid']]['set']}")
                if kind == "old" and g["sure"] and sum("ver" in d for d in done) < 110 and time.time() - t0 < 1200:
                    v = pc.check(im, r["t"], C, r["lang"], g["word"], [])       # no hint from the title about which version
                    if v:
                        s = C.c[v["shown"]]
                        near = [v["shown"]] + [p for p, _, m in v["twins"] if abs(m) < 0.15 and p != v["shown"]]
                        rec["ver"] = {"ok": v["shown"] in r["ids"] or any(C.c[p]["num"] == s["num"] and C.c[p]["set"] == s["set"] for p in r["ids"]), "sure": bool(v["sure"]),
                                      "shows": f"{s['name']} {s['num']} {s['set']}", "lo": min(C.c[p]["lo"] for p in near), "hi": max(C.c[p]["hi"] for p in near),
                                      "true_lo": min(C.c[p]["lo"] for p in r["ids"]), "true_hi": max(C.c[p]["hi"] for p in r["ids"])}
            done.append(rec)
    json.dump(done, open(os.path.join(HERE, "photoname_test.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    o = [d for d in done if d["kind"] == "old"]
    L = [d for d in o if d["inlib"]]
    s = [d for d in o if d.get("sure")]
    n = [d for d in done if d["kind"] == "neg"]
    v = [d["ver"] for d in done if d.get("ver")]
    vs = [x for x in v if x["sure"]]
    out = [f"older cards {len(o)}, in library {len(L)}", f"named confidently {len(s)}, right {sum(d['ok'] for d in s)}",
           f"of those in the library: named {sum(bool(d.get('sure')) for d in L)}", f"modern cards {len(n)}, named confidently {sum(bool(d.get('sure')) for d in n)} (right Pokemon {sum(bool(d.get('sure') and d.get('ok')) for d in n)})",
           f"version: {len(v)} tried, sure {len(vs)}, right {sum(x['ok'] for x in vs)}", f"seconds {time.time() - t0:.0f} for {len(done)}"]
    open(os.path.join(HERE, "photoname_test.md"), "w").write("# Photo naming test\n" + "\n".join("- " + x for x in out) + "\n")
    print("\n".join("photoname: " + x for x in out))


if __name__ == "__main__":
    test()
