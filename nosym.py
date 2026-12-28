#!/usr/bin/env python3
"""Jungle "no symbol" finder: does the photo of an English Jungle holo have the set symbol under its picture?

Some unlimited Jungle holos were printed without the symbol, and that error version is worth several times more in high
grades. Sellers don't always notice. This lines the photo up with TCGplayer's picture of the card and looks at the spot
where the symbol belongs.

  missing  no symbol there: a likely error card whatever the title says -> listed in the summary (open the photos)
  symbol   the symbol is there: an ordinary card, even if the title says no symbol
  unsure   blurry, glare, angled, back of card, stock art, or not lined up well enough to call

Reads listings.json. Writes nosym.json (each photo read once). Run with "--test" to read everything again and save
nosym_test.json and nosym_test.jpg (one crop per listing). No eBay calls: only photos whose address is already saved.
"""
import json, os, re, sys, time
from datetime import datetime, timedelta, timezone

import cv2
import numpy as np

from enrich import FIRST, NOSYM, SKIP_CC
from feedlib import lang_of, norm
from photocheck import feats, fetch, load, match, P, ref, shrink

NAMES = ("clefable electrode flareon jolteon kangaskhan mime nidoqueen pidgeot pinsir scyther snorlax vaporeon "
         "venomoth victreebel vileplume wigglytuff").split()
PIDS = dict(zip(NAMES, [45120, 45128, 45129, 45130, 45131, 45132, 45133, 45134, 45135, 45121, 45122, 45123, 45124, 45125, 45126, 45127]))
SECS = int(os.environ.get("NOSYM_SECS", "420"))
KEEP = 60
Z = 4                                        # crop size: 4 pixels per pixel of the 400 x 558 reference
AREA = (0.835, 0.505, 0.975, 0.600)          # where to look, as shares of the card (left, top, right, bottom)
SYMBOL = (0.868, 0.530, 0.955, 0.576)        # the symbol itself


def card_of(title):
    """The Jungle holo (1-16 of 64) an English listing is about, or None."""
    tl = norm(title).lower()
    m = re.search(r"(?<![\d/])0?(\d{1,2})\s*/\s*64\b", tl)
    if lang_of(title) != "EN" or re.search(r"\blot\b|bundle|choose|pick your|set of|proxy|custom", tl):
        return None
    for i, w in enumerate(NAMES, 1):
        if w in tl and ((m and int(m.group(1)) == i) or (not m and "jungle" in tl and "holo" in tl.replace("non-holo", "").replace("non holo", ""))):
            return w
    return None


def crop(im, H, box):
    """That part of the card, straightened."""
    x0, y0, x1, y1 = box[0] * 400, box[1] * 558, box[2] * 400, box[3] * 558
    M = H @ np.float64([[1 / Z, 0, x0], [0, 1 / Z, y0], [0, 0, 1]])
    return cv2.warpPerspective(im, M, (round((x1 - x0) * Z), round((y1 - y0) * Z)), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)


def look(photo, word):
    """{"v": verdict, "c": likeness to the printed symbol, "d": share of dark ink there, "n": agreeing points}, crop"""
    r = ref(PIDS[word])
    small = shrink(photo, 1100)
    pf = feats(small)
    if not r or not pf:
        return {"v": "unsure"}, None
    n, H = match(pf, r)
    if H is None or n < 30:
        return {"v": "unsure", "n": n}, None
    s = photo.shape[1] / small.shape[1]
    H = np.diag([s, s, 1.0]) @ H
    g = lambda im: cv2.GaussianBlur(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY), (0, 0), 1.5)
    view = crop(photo, H, AREA)
    seen, tmpl = g(view), g(crop(r[0], np.eye(3), SYMBOL))
    res = cv2.matchTemplate(seen, tmpl, cv2.TM_CCOEFF_NORMED)
    c, at = cv2.minMaxLoc(res)[1], cv2.minMaxLoc(res)[3]
    x, y = round((SYMBOL[0] - AREA[0]) * 400 * Z), round((SYMBOL[1] - AREA[1]) * 558 * Z)
    spot = seen[y:y + tmpl.shape[0], x:x + tmpl.shape[1]].astype(np.float32)
    d = float((spot < 0.62 * np.percentile(spot, 80)).mean())
    sharp = float(np.linalg.norm(H[:2, 0]))                      # photo pixels per reference pixel
    out = {"c": round(float(c), 2), "d": round(d, 3), "n": n, "px": round(sharp, 2), "at": [int(at[0]) - x, int(at[1]) - y]}
    out["v"] = verdict(out)
    return out, view


def verdict(o):
    """Tested on 239 live listings (28 Dec 2026): 34 labelled or visibly missing scored 0.41-0.55, ordinary cards 0.72 and up."""
    if o["n"] >= 60 and o["c"] >= 0.7:
        return "symbol"
    if o["n"] >= 60 and o["c"] <= 0.57 and abs(o["px"]) >= 0.7:
        return "missing"
    return "unsure"


def main():
    t0, test = time.time(), "--test" in sys.argv
    L = load("listings.json", {"items": []})["items"]
    today = datetime.now(timezone.utc).date()
    live = {str(x["id"]) for x in L}
    old = {} if test else {i: r for i, r in (load("nosym.json", {}).get("items") or {}).items()
                           if i in live and r.get("day", "") >= str(today - timedelta(days=KEEP))}
    Q = [(x, w) for x in L if x.get("img") and x.get("country") not in SKIP_CC and not x.get("lot") and str(x["id"]) not in old
         for w in [card_of(x.get("title", ""))] if w]
    Q.sort(key=lambda q: q[0].get("country") not in ("AU", "NZ"))
    tiles = []
    for x, w in Q:
        if time.time() - t0 > SECS and not test:
            break
        im = fetch(f"https://i.ebayimg.com/images/g/{x['img']}/s-l1600.jpg")
        if im is None:
            continue
        r, view = look(im, w)
        t = x["title"]
        r.update(day=str(today), card=w, said=int(bool(NOSYM.search(t))), first=int(bool(FIRST.search(t))))
        old[str(x["id"])] = r
        if test:
            r["t"] = t
            if view is not None:
                tile = cv2.copyMakeBorder(cv2.resize(view, (224, 212)), 0, 40, 4, 4, cv2.BORDER_CONSTANT, value=(255, 255, 255))
                for k, s in enumerate((f"{x['id']}", f"{r['v'][:4]} c{r['c']} d{r['d']} {'SAID ' if r['said'] else ''}{'1st' if r['first'] else ''}")):
                    cv2.putText(tile, s, (6, 227 + 17 * k), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 200) if r["said"] else (0, 0, 0), 1, cv2.LINE_AA)
                tiles.append(((r["c"]), tile))
    count = {v: sum(1 for r in old.values() if r["v"] == v) for v in ("missing", "symbol", "unsure")}
    print("nosym:", len(Q), "to read;", count, f"{time.time() - t0:.0f}s")
    f = "nosym_test.json" if test else "nosym.json"
    json.dump({"generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M+00:00"), "count": count, "items": old},
              open(P(f), "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    if tiles:
        tiles = [t for _, t in sorted(tiles, key=lambda q: q[0])]
        tiles += [np.full_like(tiles[0], 255)] * (-len(tiles) % 8)
        for k in range(0, len(tiles), 48):
            part = tiles[k:k + 48]
            cv2.imwrite(P(f"nosym_test{k // 48}.jpg"), np.vstack([np.hstack(part[j:j + 8]) for j in range(0, len(part), 8)]))


if __name__ == "__main__":
    main()
