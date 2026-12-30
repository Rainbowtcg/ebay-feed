#!/usr/bin/env python3
"""Copies the weekly rescan's hand-checked data from the private finder page into index.html, so both show the same list.

Usage: python3 -I sync_rescan.py <saved private page.html> [index.html]
Only the data blocks named below are copied; the page's own code, want list and settings are left alone. It stops without writing if a
block is missing, has shrunk by more than half, or holds something personal (this page is public).
"""
import re, sys

BLOCKS = ["GB0", "EBR", "EBX", "EBA", "DROPPED", "OVR", "VER", "TG", "SS", "YJ", "ERA_HIT", "SEALED_PG", "SEALED_L", "NR_RRP", "NEWREL", "NR_SOON"]
LINES = ["VERIFIED_ON", "NR_CHECKED"]
PRIVATE = re.compile(r"\b(?:postcode|phone number|home address)\b|[\w.+-]+@[\w-]+\.\w+|\b2[0-9]{3}\b(?=\s*(?:NSW|postcode))|mid[- ]north coast", re.I)


# distances from home ("about an hour from ...", "30 min from ...") and visit suggestions would show where the owner lives
NEAR = re.compile(r"""[^".;]*\b(?:min(?:ute)?s?|hours?|km|drive|close|near(?:by)?|local)\b[^".;]{0,20}\b(?:from|of|to)\s+(?:[A-Z][a-z]+|you|home)\b[^".;]*[.;]?\s*|"""
                  r"""[^".;]*\b(?:inspect it|inspect in person|drive (?:there|over)|pick (?:it )?up in person)\b[^".;]*[.;]?\s*""")


def clean(t):
    return "\n".join(NEAR.sub("", l) if NEAR.search(l) else l for l in t.split("\n"))


def block(s, name):
    m = re.search(r"^const " + name + r"=([\[{])[^\n]*\n", s, re.M)
    if not m:
        sys.exit(f"sync: {name} not found")
    end = "\n];" if m.group(1) == "[" else "\n};"
    j = s.index(end, m.end() - 1) + len(end)
    return m.start(), j


def main():
    src = open(sys.argv[1], encoding="utf-8").read()
    dst = sys.argv[2] if len(sys.argv) > 2 else "index.html"
    s = open(dst, encoding="utf-8", newline="").read()
    for n in BLOCKS:
        a, b = block(src, n)
        c, d = block(s, n)
        new, old = clean(src[a:b]), s[c:d]
        if len(new) < len(old) / 2 and n not in ("NR_SOON", "NEWREL", "SEALED_L", "DROPPED"):      # short lists shrink honestly
            sys.exit(f"sync: {n} is less than half its old size, nothing written")
        hit = PRIVATE.search(new)
        if hit and not PRIVATE.search(old):
            sys.exit(f"sync: {n} seems to hold something personal, nothing written")
        print(f"{n}: {old.count(chr(10))} -> {new.count(chr(10))} lines{'' if new != old else ' (same)'}")
        s = s[:c] + new + s[d:]
    for n in LINES:
        rx = re.compile(r"^const " + n + r"=.*$", re.M)
        m = rx.search(src)
        s = rx.sub(lambda _: m.group(0), s, count=1)
    when = re.search(r'^const VERIFIED_ON="([^",]+)', s, re.M).group(1)
    s = re.sub(r"(listings checked by hand on the last rescan \()[^)]*\)", lambda m: m.group(1) + when + ")", s)
    s = re.sub(r"<b>(?:Older hand|Hand)-checked list</b> \([^)]*\)[^<]*</summary>", f"<b>Hand-checked list</b> (last rescan {when}): some may have sold since</summary>", s)
    open(dst, "w", encoding="utf-8", newline="").write(s)
    print("sync: hand-checked list is now", when)


if __name__ == "__main__":
    main()
