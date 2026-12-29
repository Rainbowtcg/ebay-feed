#!/usr/bin/env python3
"""Adds card values for cards the feed keeps listing without one, so more listings can be judged against sold prices.

Each run takes up to GROW_MAX cards that have live listings but no value in values.json (want-list cards first,
then Japanese, then the cards with the most live copies), finds each one's own PriceCharting page and adds it to
values.json in the same form as the hand-made rows:
  - Raw, PSA 7, PSA 8, PSA 9, PSA 10 = median of the last 90 days' sales when there are 3+ (the last 30 days when lower),
    otherwise PriceCharting's average (that grade is listed in "thin")
  - Japanese 1st Edition and unlimited are separate PriceCharting pages and stay separate here
  - "auto": 1 marks rows added this way; values_refresh.py keeps them current like the others
Safety: a row is only kept when it matches the live listing it was made from (same number, name, set words,
language, 1st Edition / reverse / shadowless), and cards PriceCharting can't match are retried after RETRY_DAYS.
Cards whose live copies later sit far under the value get listed in "Values to recheck" by enrich.py as usual.

Reads   listings.json, stores.json, values.json, values_grow.json (cards already tried)
Writes  values.json, values_grow.json, values_grow.md (what was added / not found)
Read-only towards eBay and shops: it only reads PriceCharting pages, politely spaced.
"""
import json, os, re, sys, time, urllib.parse
from datetime import date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pc_prices import usd_aud, Blocked  # noqa: E402
from pc_more import search_blocked, find_card, read_page, value, set_words, jp_set, SELLER_CODE  # noqa: E402
from megacash_prices import card_of  # noqa: E402
from feedlib import grade_of, lang_of, land_aud, norm, REPRINT, fix_spelling  # noqa: E402
from enrich import Values, MODERN, NEWER, SV_MEP, SKIP_CC, FIRST, REV, PRE, ODD, NOSYM  # noqa: E402

GROW_MAX = int(os.environ.get("GROW_MAX", "150"))   # was 400: new cards were using up lookups the existing values needed
GROW_SECS = int(os.environ.get("GROW_SECS", str(21 * 60)))   # stop before the workflow's 25-minute step limit
RETRY_DAYS = 14
MIN_PRICE = 30                       # A$: cheaper cards aren't worth a lookup
GRADES = [("Raw", "raw"), ("PSA 4", "g4"), ("PSA 5", "g5"), ("PSA 6", "g6"), ("PSA 7", "g7"), ("PSA 8", "g8"), ("PSA 9", "g9"), ("PSA 10", "g10")]
USEFUL = {"Raw", "PSA 7", "PSA 8", "PSA 9", "PSA 10"}   # listings worth a lookup (low grades are read, not hunted)
# words card_of() sometimes takes for the card's name that are really set codes, rarities or packaging
NOT_NAME = set("xy sm bw dp neo sealed promo mc rr rrr hr sr ur ar chr csr sar sir pokemon japanese holo rare lv "
               "nm no near mint dpbp vintage unlimited card old back".split())


PROMO_NUM = re.compile(r"\b0*(\d{1,3})\s*/\s*((?:SM|XY|BW|DPT?|L|S|SV|M|ADV|PCG|DP)\s*-?\s*P)\b", re.I)
TAIL_SKIP = set("psa cgc bgs gem mint mt holo rare card cards pokemon japanese promo 1st edition ed unlimited the of".split())


def name_of(title):
    """card_of() for a title, with set codes / rarity letters taken out of the name; None when no real name is left."""
    c = card_of(fix_spelling(title))
    js = jp_set(title) if lang_of(title) == "JP" else None
    if lang_of(title) == "JP":
        c["jp"] = True        # titles like "Gengar DPBP 102 Space-Time Creation" are Japanese without saying so
    drop = js[2] if js else set()
    name = [w for w in c["name"] if w not in NOT_NAME and w not in drop and not SELLER_CODE.match(w)]
    if js:
        c["pcsets"], c["setkeys"] = js[0], js[1]
        # search PriceCharting with the card name, number and its Japanese set name, not the seller's wording
        setname = js[0][0].replace("pokemon-japanese-", "").replace("-", " ").replace("%27", "'")
        c["query"] = " ".join(name + [str(c.get("num") or "").replace("#", ""), "japanese", setname]).strip()
    if not any(len(w) >= 3 for w in name):
        # "1998 Pokemon Japanese Gym #107 Rocket's Hitmonchan Holo": the name comes after the number
        m = re.search(r"#?\b\d{1,3}(?:/\S+)?\s+(.*)", re.sub(r"^\s*(19|20)\d\d\b", "", fix_spelling(title)))
        tail = re.findall(r"[a-z][a-z'.]+", m.group(1).lower()) if m else []
        name = [w for w in tail if w not in NOT_NAME and w not in drop and w not in TAIL_SKIP][:3]
        if not any(len(w) >= 3 for w in name):
            return None
        if js:
            setname = js[0][0].replace("pokemon-japanese-", "").replace("-", " ").replace("%27", "'")
            c["query"] = " ".join(name + [str(c.get("num") or "").replace("#", ""), "japanese", setname]).strip()
        else:
            c["query"] = " ".join(name + [str(c.get("num") or "")]).strip()
    pm = PROMO_NUM.search(title)
    if pm:   # promo numbers: PriceCharting writes them 81/SM-P (slug "81sm-p"), so search and match that way
        n, code = str(int(pm.group(1))), pm.group(2).upper().replace(" ", "")
        code = code if code.endswith("-P") else code[:-1] + "-P"
        c["num"], c["promo"] = f"{n}{code.lower()}", True
        c["query"] = " ".join(name + [f"{n}/{code}", "japanese" if c.get("jp") else ""]).strip()
        c.pop("pcsets", None)
    c["name"] = name
    c["query"] = " ".join(w for w in c["query"].split() if w.lower() not in ("sealed",))
    return c


def P(n):
    return os.path.join(HERE, n)


def load(n, d):
    try:
        return json.load(open(P(n), encoding="utf-8"))
    except Exception:
        return d


def candidates(items, V):
    """{ident: {"t": sample title, "nm": bool, "num": .., "lang": .., "n": copies, "want": bool, "top": max A$}}"""
    out = {}
    for x in items:
        t = fix_spelling(x.get("title") or "")
        if (x.get("country") in SKIP_CC or x.get("flag") or x.get("sealed") or x.get("var") or x.get("lot") or REPRINT.search(t)
                or SV_MEP.search(t)):
            continue
        want = str(x.get("query") or "").startswith("+")
        if (MODERN.search(t) or NEWER.search(t)) and not want:
            continue
        lang = lang_of(t)
        if lang not in ("EN", "JP"):
            continue
        nm = x.get("nm") == 1
        g = grade_of(t) or ("Raw" if nm else "")
        if g not in USEFUL or land_aud(x) < MIN_PRICE:
            continue
        if V.find(t, nm):
            continue                      # already valued
        nums = Values.nums(t)
        if len(nums) != 1:
            continue                      # no card number, or several (lots, sets): too vague to look up
        num = next(iter(nums))
        c = name_of(t)
        if not c or c["other"] or c["jp"] != (lang == "JP"):
            continue
        first, rev, sl = bool(FIRST.search(t)), bool(REV.search(t)), "shadowless" in norm(t)
        sw = sorted(set_words(dict(c, keys=[])))
        ident = "|".join([lang, num, " ".join(c["name"]), "1st" if first else "", "rev" if rev else "", "sl" if sl else "", " ".join(sw[:4])])
        e = out.setdefault(ident, {"t": t, "nm": nm, "num": num, "lang": lang, "n": 0, "want": False, "top": 0,
                                   "first": first, "rev": rev, "sl": sl})
        e["n"] += 1
        e["want"] |= want
        e["top"] = max(e["top"], land_aud(x))
    return out


def entry_for(cand, url, info, rate, today):
    """A values.json row for the card, or (None, why)."""
    t = cand["t"]
    c = name_of(t)
    path = urllib.parse.urlparse(url).path
    parts = path.strip("/").split("/")
    if len(parts) < 3:
        return None, f"odd PriceCharting link {path}"
    cset = parts[1]
    flat = cset.replace("-", "")
    if c.get("setkeys"):
        keys = list(c["setkeys"])
    else:
        keys = sorted(w for w in set_words(dict(c, keys=[])) if w in flat or (len(w) > 5 and w[:5] in flat))
    if cand["num"].startswith("No.") and not keys:
        return None, "Japanese No. card with no set named in the title (the same number is in several sets)"
    g, thin = {}, []
    for G, k in GRADES:
        usd, note = value(info, k)
        if usd:
            g[G] = round(usd * rate)
            if note.get("thin"):
                thin.append(G)
    if not g:
        return None, "PriceCharting page has no prices"
    set_name = re.sub(r"^pokemon ", "", cset.replace("-", " ")).title()
    if c.get("setkeys"):      # Japanese set found by its English name: label it that way, so later listings match it
        set_name = "Japanese " + c["setkeys"][0].title()
    label = f"{set_name} {info.get('name') or ' '.join(c['name']).title()}".strip()
    if cand["num"] not in label:
        label += f" {cand['num']}"
    # the title's printing words (promo / premium file / Dark / Shining / no symbol...) belong to the card it was matched to
    extra = [w for rx in (PRE, ODD) for w in dict.fromkeys(m.lower() for m in rx.findall(t)) if w not in label.lower()]
    if NOSYM.search(t) and not NOSYM.search(label):
        extra.append(NOSYM.search(t).group(0).lower())
    if extra:
        label += " (" + ", ".join(extra) + ")"
    row = {"id": "auto:" + cand["lang"] + ":" + path, "label": label, "lang": cand["lang"], "num": cand["num"],
           "words": list(c["name"]), "keys": keys, "first": cand["first"], "sl": cand["sl"], "rev": cand["rev"], "g": g,
           "src": f"PriceCharting {today} (recent sales median where 3+ sales; auto-added from a live listing)",
           "pc": path, "checked": today, "thin": thin, "auto": 1}
    hit = Values([dict(row, keys=row["keys"])]).find(t, cand["nm"])
    if not hit:
        return None, "the value wouldn't match its own listing (name/set words differ from PriceCharting's)"
    return row, ""


def save(data, tried):
    # forget tries older than 60 days so the file doesn't grow forever
    old = (date.today() - timedelta(days=60)).isoformat()
    tried["tried"] = {k: v for k, v in tried["tried"].items() if v.get("day", "") >= old}
    json.dump(data, open(P("values.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump(tried, open(P("values_grow.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


def main():
    today = date.today().isoformat()
    L = load("listings.json", {"items": []})
    S = load("stores.json", {"items": []})
    data = load("values.json", {"cards": []})
    tried = load("values_grow.json", {"tried": {}})
    known_pc = {e.get("pc") for e in data["cards"] if e.get("pc")}
    V = Values(data["cards"])
    items = list(L.get("items", [])) + [x for x in S.get("items", []) if x.get("available", True)]
    cands = candidates(items, V)
    retry = (date.today() - timedelta(days=RETRY_DAYS)).isoformat()
    todo = [(i, c) for i, c in cands.items() if tried["tried"].get(i, {}).get("day", "") < retry]
    # want-list cards, then dearer cards (where a missing value matters most), then Japanese, then the most-listed
    todo.sort(key=lambda ic: (not ic[1]["want"], ic[1]["top"] < 150, ic[1]["lang"] != "JP", -ic[1]["n"], -ic[1]["top"]))
    t0 = time.time()
    rate, rate_src = usd_aud()
    added, missed = [], []
    done = blocked = 0
    for ident, cand in todo[:GROW_MAX]:
        if time.time() - t0 > GROW_SECS:
            break
        done += 1
        if done % 25 == 0:   # save as it goes, so a timeout doesn't lose the run
            save(data, tried)
        if V.find(cand["t"], cand["nm"]):
            continue      # valued by a row added earlier in this run (same card, other wording)
        c = name_of(cand["t"])
        c["first"], c["rev"], c["sl"] = cand["first"], cand["rev"], cand["sl"]
        try:
            try:
                url, page = find_card(c)
            except RuntimeError:
                # second try with just the name and number (seller wording like "campaign", "sealed" or "festa"
                # pushes the right card off PriceCharting's first page of results)
                simple = " ".join(c["name"] + [cand["num"].replace("No.", "#")] + (["japanese"] if c.get("jp") else []))
                if simple.lower() == c["query"].lower():
                    raise
                time.sleep(1.5)
                url, page = find_card(dict(c, query=simple))
            info = read_page(page)
            path = urllib.parse.urlparse(url).path
            row, why = entry_for(cand, url, info, rate, today)
            if row and path in known_pc:
                # the page is already valued under another label that this listing's title doesn't match:
                # keep a second row for the same page so listings worded this way get the value too
                row["alias"] = 1
                row["id"] += ":" + ident[:60]
        except Blocked:
            blocked += 1          # refused, not "no such card": don't shelve it for RETRY_DAYS
            done -= 1
            if search_blocked():
                break             # every new card needs a search, so there is nothing more to do this run
            time.sleep(1.5)
            continue
        except Exception as ex:
            row, why = None, str(ex)[:160]
        tried["tried"][ident] = {"day": today, "ok": bool(row), "why": why}
        if row:
            data["cards"].append(row)
            known_pc.add(row["pc"])
            V = Values(data["cards"])
            added.append(f"- {row['label']} ({row['lang']}): " + ", ".join(f"{k} A${v:,}" for k, v in row["g"].items())
                         + f" — from “{cand['t'][:70]}” · https://www.pricecharting.com{row['pc']}")
        else:
            missed.append(f"- {cand['t'][:80]}: {why}")
        time.sleep(1.5)
    save(data, tried)
    left = max(0, len(todo) - done)
    md = [f"# New card values {today}",
          f"{len(added)} cards added from PriceCharting at US$1 = A${rate} ({rate_src}); {len(missed)} not matched; "
          f"{left} unvalued cards still waiting; {len(data['cards'])} cards valued in all."
          + (" ⚠️ PriceCharting refused the searches, so the run stopped early; those cards are retried next run." if blocked else ""), ""]
    if added:
        md += ["## Added"] + added + [""]
    if missed:
        md += ["## Not matched (retried after %d days)" % RETRY_DAYS] + missed[:80] + [""]
    open(P("values_grow.md"), "w", encoding="utf-8").write("\n".join(md))
    print(f"values grow: {len(added)} added, {len(missed)} not matched, {left} still waiting")


if __name__ == "__main__":
    main()
