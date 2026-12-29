"""Watched sellers: reports each new listing (or a price drop of 10%+) from the names in watched_sellers.txt.
Leaves out played cards and ones priced over every version the card could be. State lives in fresh_log.json ("watch").
Read only: it never bids, buys or contacts anyone."""
import os
import re
import subprocess
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
OVER = 1.5           # asking up to 50% over still counts: most take offers, and a clean card can be worth it for grading


def sellers():
    try:
        L = [l.split("#")[0].split() for l in open(os.path.join(HERE, "watched_sellers.txt"), encoding="utf-8")]
    except FileNotFoundError:
        return {}
    return {l[0].lower(): (l[1] if len(l) > 1 else "") for l in L if l}


def versions(title, cards):
    """Every card the title could mean: same name, and the same number or the same set size (titles get one of them wrong)."""
    t = " " + re.sub(r"[^a-z0-9/]+", " ", title.lower().replace("é", "e")) + " "
    m = re.search(r"\b0*(\d+)\s?/\s?0*(\d+)\b", t)
    if not m:
        return [], False
    n, tot = m.groups()
    hits = []
    for c in (cards.values() if isinstance(cards, dict) else cards):
        p = re.match(r"0*(\d+)/0*(\d+)$", str(c[0]))
        if not p or c[6] != "EN" or not c[5]:
            continue
        name = re.sub(r"[^a-z0-9]+", " ", re.sub(r"\s+\d+[ /]\d+$|\(.*?\)", "", c[1].lower().replace("é", "e"))).strip()
        if name and f" {name} " in t and (p[1] == n or p[2] == tot):
            hits.append((len(name), p[1] == n and p[2] == tot, c))
    if not hits:
        return [], False
    top = max(h[0] for h in hits)                      # "Dark Dragonair" beats "Dragonair"
    hits = [h for h in hits if h[0] == top]
    exact = [h for h in hits if h[1]]
    return [h[2] for h in (exact or hits)], bool(exact)


def run(es, tok, call, st, cards):
    """Looks at each watched seller once. Returns the lines to report and marks what was seen in st["watch"]."""
    found = []
    seen = st.setdefault("watch", {})
    for s, since in sellers().items():
        try:
            res = call(es.search, tok, "pokemon", "AU", sellers=[s], sort="newlyListed")
        except Exception as e:
            print("seller watch failed:", s, str(e)[:120])
            continue
        for it in res.get("itemSummaries") or []:
            if ((it.get("seller") or {}).get("username") or "").lower() != s:
                continue
            i = it.get("legacyItemId") or ((it.get("itemId") or "").split("|") + ["", ""])[1]
            cur = (it.get("price") or {}).get("value") or (it.get("currentBidPrice") or {}).get("value")
            if not i or not cur:
                continue
            cur, old = float(cur), seen.get(i)
            if old is None and (it.get("itemCreationDate") or "9") < since:
                seen[i] = cur
                continue
            if old is not None and cur > old * 0.9:
                continue
            seen[i] = cur
            t, sh = it.get("title") or "", (it.get("shippingOptions") or [{}])[0].get("shippingCost") or {}
            post = float(sh["value"]) if sh.get("value") not in (None, "") else None
            pl = cur + (post if post is not None else 7)
            vs, exact = versions(t, cards)
            if vs and pl > OVER * max(c[5] for c in vs):
                print("seller watch: over every version,", t[:70])
                continue
            cond, pics = "", 0
            try:
                page = call(es.get_item, tok, i)
                asp = es.aspects(page)
                cond = asp.get("card condition") or ""
                pics = 1 + len(page.get("additionalImages") or [])
            except Exception:
                pass
            if re.search(r"played|poor|damaged|excellent", cond, re.I) and not re.search(r"near mint", cond, re.I):
                print("seller watch: played,", t[:70])
                continue
            val = "; ".join(f"{c[3].replace('Holofoil', 'holo')} A${c[5]:,}" + ("" if exact else f" ({c[0]} {c[2]})") for c in sorted(vs, key=lambda c: c[5])[:5])
            auc = "AUCTION" in (it.get("buyingOptions") or []) and "FIXED_PRICE" not in (it.get("buyingOptions") or [])
            low = min((c[5] for c in vs), default=0)
            found.append(dict(i=i, t=t, line=(
                f"- **{t[:110]}** ({s})  \n  {'price drop from A$%.2f, ' % old if old else ''}{'auction at ' if auc else ''}**A${cur:.2f}** + "
                f"{'A$%.2f post' % post if post is not None else 'post not shown'}{', takes offers' if 'BEST_OFFER' in (it.get('buyingOptions') or []) else ''}"
                f"; condition: {cond or 'not given'}; {pics} photo{'' if pics == 1 else 's'}  \n  TCGplayer near mint: {val or 'no match'}"
                + ("" if exact or not vs else ". The number and set in the title don't match, so go by the card's bottom corner")
                + (". Only a good price if it's the dearer version: look for foil in the photo" if vs and pl > low * 1.05 else "")
                + f"  \n  https://www.ebay.com.au/itm/{i}")))
    return found


def alert(found):
    who = os.environ.get("ALERT_MENTION", "Rainbowtcg")
    more = f" +{len(found) - 1} more" if len(found) > 1 else ""
    r = subprocess.run(["gh", "issue", "create", "--title", f"Watched seller: {found[0]['t'][:70]}{more}", "--body",
                        f"@{who} New from a seller you're watching. Check the photos and sold prices first.\n\n" + "\n".join(f["line"] for f in found[:12])],
                       capture_output=True, text=True, timeout=120)
    print(r.stdout.strip() or r.stderr.strip())
    return r.returncode == 0
