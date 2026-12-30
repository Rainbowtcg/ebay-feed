"""Watched cards: reports each new listing (or a price drop of 10%+) of the cards in watched_cards.txt, at or under a price limit.
Leaves out played cards, lots and reprints. State lives in fresh_log.json ("cards").
Read only: it never bids, buys or contacts anyone."""
import os
import re
import subprocess

from enrich import SLAB
from feedlib import land_aud, landed_aud

HERE = os.path.dirname(os.path.abspath(__file__))
TEN = re.compile(r"\b(psa|cgc|bgs|tag|ace|sgc|ars|cga|gem|pristine|mint|grade[d]?)\D{0,12}10\b", re.I)
PLAYED = re.compile(r"played|poor|damaged|excellent", re.I)
BAD = re.compile(r"\b(dmg|damaged|creased|proxy|custom|orica|jumbo|oversized?|sleeves?|playmat|choose|pick your|lp|mp)\b", re.I)


def cards():
    out = []
    try:
        L = open(os.path.join(HERE, "watched_cards.txt"), encoding="utf-8").read().splitlines()
    except FileNotFoundError:
        return out
    for l in L:
        if not l.strip() or l.startswith("#"):
            continue
        # the title pattern may hold "|" itself, so columns are split on " | " with spaces
        name, where, q, rx, caps, since = [x.strip() for x in l.split(" | ")]
        out.append((name, where.split(","), q, re.compile(rx, re.I), [float(x) for x in caps.split(",")], since))
    return out


def run(es, tok, call, st):
    """One search per country for each different search text. Returns what to report and marks it in st["cards"]."""
    found, seen, got = [], st.setdefault("cards", {}), {}
    for name, where, q, rx, caps, since in cards():
        for c in where:
            if (q, c) not in got:
                try:
                    got[q, c] = call(es.search, tok, q, c, sort="newlyListed").get("itemSummaries") or []
                except Exception as e:
                    print("card watch failed:", name, c, str(e)[:120])
                    got[q, c] = []
            for it in got[q, c]:
                t = it.get("title") or ""
                i = it.get("legacyItemId") or ((it.get("itemId") or "").split("|") + ["", ""])[1]
                if not i or not rx.search(t) or BAD.search(t) or es.reprint_hit(t):
                    continue
                opts = it.get("buyingOptions") or []
                auc = "AUCTION" in opts and "FIXED_PRICE" not in opts
                pr = (it.get("currentBidPrice") if auc else None) or it.get("price") or it.get("currentBidPrice") or {}
                sh = (it.get("shippingOptions") or [{}])[0].get("shippingCost") or {}
                x = {"price": pr.get("value"), "currency": pr.get("currency"), "post": sh.get("value"), "postCurrency": sh.get("currency"),
                     "options": opts, "country": (it.get("itemLocation") or {}).get("country") or c}
                p = land_aud(x)
                if not p:
                    continue
                pl, old = round(landed_aud(x, p), 2), seen.get(i)
                if old is None and (it.get("itemCreationDate") or "9") < since:
                    seen[i] = pl
                    continue
                if old is not None and (auc or pl > old * 0.9):      # a rising bid isn't news
                    continue
                seen[i] = pl
                slab = bool(SLAB.search(t))
                cap = caps[0] if not slab else caps[2] if TEN.search(t) else caps[1]
                if pl > cap:
                    print(f"card watch: A${pl} is over A${cap:.0f},", t[:70])
                    continue
                cond, pics = "", 0
                try:
                    page = call(es.get_item, tok, i)
                    cond = es.aspects(page).get("card condition") or ""
                    pics = 1 + len(page.get("additionalImages") or [])
                except Exception:
                    pass
                if not slab and PLAYED.search(cond) and not re.search("near mint", cond, re.I):
                    print("card watch: played,", t[:70])
                    continue
                seller = (it.get("seller") or {}).get("username") or "?"
                found.append(dict(i=i, t=name, line=(
                    f"- **{name}**: {t[:110]} ({x['country']}, {seller})  \n  {'price drop from A$%.2f, ' % old if old else ''}{'auction, now ' if auc else ''}"
                    f"**A${pl:,.2f}** delivered{'' if sh.get('value') not in (None, '') else ' (post is a guess)'}{', takes offers' if 'BEST_OFFER' in opts else ''}"
                    f"; limit A${cap:,.0f}; condition: {cond or 'not given'}; {pics or '?'} photos  \n  https://www.ebay.com.au/itm/{i}")))
    return found


def alert(found):
    who = os.environ.get("ALERT_MENTION", "Rainbowtcg")
    more = f" +{len(found) - 1} more" if len(found) > 1 else ""
    r = subprocess.run(["gh", "issue", "create", "--title", f"Watched card: {found[0]['t'][:70]}{more}", "--body",
                        f"@{who} New copy of a card you're watching. Check the photos and sold prices first.\n\n" + "\n".join(f["line"] for f in found[:12])],
                       capture_output=True, text=True, timeout=120)
    print(r.stdout.strip() or r.stderr.strip())
    return r.returncode == 0
