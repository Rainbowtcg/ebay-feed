#!/usr/bin/env python3
"""Second source of sold prices: PokeInvest's official price API (https://www.pokeinvest.io/developers).

PriceCharting stopped answering most of the feed's page lookups in late December 2026, so card values were ageing. This asks an
API that is meant for programs instead. With a free key (GitHub secret POKEINVEST_KEY) it gives 500 calls a month, shared out evenly
over the days left; with no key it allows 10 calls a day, and this uses at most KEYLESS of them.

One call per card: median sold price ungraded and at PSA 7, 8, 9 and 10, with the number of sales behind each. The calls go to
  1 new finds only TCGplayer has priced, and cards with no sold price that are far under other copies (fresh.json, best.json)
  2 cards about to be recommended (best.json, auctions.json, bins.json), including ones only TCGplayer has a price for so far
  3 cards with a live copy near their value, oldest price first
Safety, as in values_refresh.py: hand-researched rows are left alone, a grade with fewer than 3 sales is marked thin, estimates are
not used, and a price more than 3x or under a third of the old one is not written but listed in pi_prices.md.

Writes values.json, pi_state.json (calls used), pi_prices.md. Credit shown on the pages: "Prices by PokeInvest".
"""
import calendar, json, os, re, sys, time, urllib.error, urllib.request
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from enrich import TcgPrices, Values  # noqa: E402
from feedlib import SETS, lang_of, set_of  # noqa: E402
from pc_prices import usd_aud  # noqa: E402

API = "https://www.pokeinvest.io/api/prices/"
MONTH, SPARE, KEYLESS, STALE = 500, 25, 8, 6
AUTO_SRC = re.compile(r"^(Finder benchmark|PriceCharting|PokeInvest)", re.I)
WANT = {"7": "PSA 7", "8": "PSA 8", "9": "PSA 9", "10": "PSA 10"}
P = lambda f: os.path.join(HERE, f)


def load(f, d):
    try:
        return json.load(open(P(f), encoding="utf-8"))
    except Exception:
        return d


def allowance(state, key, today):
    """Calls this run may make."""
    if not key:
        return KEYLESS - (state.get("keyless") or {}).get(today.isoformat(), 0)
    used = (state.get("months") or {}).get(today.isoformat()[:7], 0)
    days = calendar.monthrange(today.year, today.month)[1] - today.day + 1
    return max(0, (MONTH - SPARE - used)) // days


def ask(pid, key):
    h = {"Accept": "application/json", "User-Agent": "ebay-feed (personal card finder)"}
    if key:
        h["X-API-Key"] = key
    with urllib.request.urlopen(urllib.request.Request(API + str(pid), headers=h), timeout=30) as r:
        return json.load(r)


def read(d, rate):
    """({grade: A$}, [thin grades]) from one API answer."""
    g, thin = {}, []

    def put(k, x):
        usd, n = x.get("median_usd"), x.get("sales") or 0
        if not usd or n < 1 or re.search(r"estimat|model|unconfirmed", str(x.get("basis") or ""), re.I):
            return
        g[k] = round(float(usd) * rate)
        if n < 3:
            thin.append(k)
    put("Raw", d.get("ungraded") or {})
    for x in d.get("graded") or []:
        k = WANT.get(re.sub(r"\.0$", "", str(x.get("grade") or "").upper().replace("PSA", "").strip()))
        if k and str(x.get("grader") or "PSA").upper() == "PSA":
            put(k, x)
    return g, thin


def out_of_order(g):
    """Grades whose price is above a higher grade's: one of the two rests on an odd sale, so both count as thin."""
    k = [x for x in ("PSA 7", "PSA 8", "PSA 9", "PSA 10") if g.get(x)]
    return {x for i, a in enumerate(k) for b in k[i + 1:] if g[a] > g[b] for x in (a, b)}


def plain(d):
    """True when the answer is for the ordinary printing, not a reverse holo, 1st Edition, stamped or jumbo one."""
    return not re.search(r"reverse|1st|first ed|jumbo|stamp|staff|error", str(d.get("name") or ""), re.I)


def same_name(d, c):
    """The answer names the same Pokemon. Apostrophes are ignored on both sides: "Rocket's Zapdos" used to be thrown away."""
    low = lambda s: re.sub(r"[^a-z ]", "", str(s or "").lower())
    words = [low(w) for w in c["words"] if low(w) not in ("rare", "secret", "full", "art", "holo")]
    return all(w in low(d.get("name")) for w in words[-2:] if len(w) > 2 and w not in ("lv",))


def new_row(title, hit, num):
    """A values.json row for a card without a sold price until now."""
    aud, label, url = hit
    name = label.split(" (")[0]
    words = [w for w in re.findall(r"[a-z]+", name.lower().replace("'", "")) if len(w) >= 2 and w not in ("shiny", "full", "art", "holo", "secret", "alpha", "omega")]
    return {"id": "pi:EN:" + url.rsplit("/", 1)[-1], "label": f"{label.split(' - ')[-1].split(',')[0].rstrip(')') if ' - ' in label else ''} {name} {num}".strip(),
            "lang": "EN", "num": num, "words": words, "keys": [], "first": False, "sl": False, "rev": False, "g": {}, "auto": 1}


def todo(cards, T, today):
    """[(values row, TCGplayer id, is new)] in the order worth asking."""
    stale = (today - timedelta(days=STALE)).isoformat()
    best, au, bn = load("best.json", {}), load("auctions.json", {}), load("bins.json", {})
    fr = load("fresh.json", {})
    hot = [x for x in fr.get("finds") or [] if x.get("tcg")] + [dict(x, np=1) for x in (fr.get("leads") or []) + (best.get("noprice") or [])]
    hot += [x for k in ("buys", "auctions", "offers") for x in best.get(k) or []] + (au.get("items") or []) + (au.get("nobid") or []) + (bn.get("items") or [])
    V, out, seen = Values(cards), [], set()
    by_lab = {re.sub(r"\s+", " ", c["label"])[:80]: c for c in cards}

    def add(c, title):
        if c.get("id") in seen or c.get("rev") or c.get("first") or c.get("sl") or not AUTO_SRC.search(c.get("src") or "PriceCharting") or c.get("checked", "") >= stale:
            return
        hit = T.find(title)
        if hit:
            seen.add(c.get("id"))
            out.append((c, hit[2].rsplit("/", 1)[-1], False))
    def jp_row(t):
        """(row, TCGplayer id) for a Japanese card: only when a promo code (179/SM-P) or a named set makes the number unique."""
        hit, nums, code = T.find(t), Values.nums(t), set_of(t)
        if not hit or len(nums) != 1 or re.search(r"reverse|mirror|1st|staff|stamp|error", t, re.I):
            return None
        num = next(iter(nums))
        promo = num.upper().endswith("-P")
        keys = [] if promo else [k for k, c in SETS if c == code and k in t.lower()]
        if num.startswith("No.") or not promo and not keys:
            return None
        row = dict(new_row(t, hit, num), lang="JP", keys=keys, id="pi:JP:" + hit[2].rsplit("/", 1)[-1])
        row["label"] = f"Japanese {keys[0].strip().title() + ' ' if keys else ''}{hit[1].split(' (')[0]} {num}" + (" promo" if re.search(r"\bpromo\b", t, re.I) else "")
        return row, hit[2].rsplit("/", 1)[-1]
    label = lambda c: c["label"] + (" Japanese" if c["lang"] == "JP" and "apan" not in c["label"] else "")
    for x in hot:
        c = by_lab.get(re.sub(r"\s+", " ", x.get("lab") or "")[:80])
        if c:
            add(c, label(c))
        elif (x.get("tcg") or x.get("np")) and lang_of(x.get("t") or "") == "JP":
            z = jp_row(x["t"])
            if z and z[0]["words"] and z[0]["id"] not in seen and not V.find(x["t"], True) and Values([dict(z[0], g=dict.fromkeys(("Raw", *WANT.values()), 1))]).find(x["t"], True):
                seen.add(z[0]["id"])
                out.append((z[0], z[1], True))
        elif (x.get("tcg") or x.get("np")) and lang_of(x.get("t") or "") == "EN" and not re.search(r"reverse|1st|staff|stamp|error|prerelease", x["t"], re.I):
            hit, nums = T.find(x["t"]), re.findall(r"\b(\d{1,3})/(\d{2,3})\b", x["t"])
            if hit and len(nums) == 1 and not V.find(x["t"], True):
                row = new_row(x["t"], hit, f"{int(nums[0][0])}/{int(nums[0][1])}")
                if row["words"] and row["id"] not in seen and (Values([dict(row, g=dict.fromkeys(("Raw", *WANT.values()), 1))]).find(x["t"], True)):
                    seen.add(row["id"])
                    out.append((row, row["id"].rsplit(":", 1)[-1], True))
    try:
        from values_refresh import in_use
        _, near = in_use(cards)
    except Exception:
        near = set()
    for c in sorted((c for c in cards if c.get("id") in near), key=lambda c: c.get("checked", "")):
        add(c, label(c))
    return out


def main():
    key, today = os.environ.get("POKEINVEST_KEY", "").strip(), date.today()
    state = load("pi_state.json", {})
    n = min(allowance(state, key, today), int(os.environ.get("PI_MAX", "99")))
    data, T = load("values.json", {"cards": []}), TcgPrices(load("tcg.json", {}))
    rate, src = usd_aud()
    jobs = todo(data["cards"], T, today) if n > 0 else []
    done, held, bad, calls, note, first = [], [], [], 0, "", None
    gone = (today - timedelta(days=14)).isoformat()      # cards it had no usable answer for aren't asked again for two weeks
    no = state["no"] = {k: v for k, v in (state.get("no") or {}).items() if v >= gone}
    jobs = [j for j in jobs if str(j[1]) not in no]
    for c, pid, new in jobs[:n]:
        calls += 1
        try:
            d = ask(pid, key)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 429):
                note = {429: "the call limit was reached", 401: "the key was not accepted", 403: "the request was refused"}[e.code]
                break
            bad.append(f"- {c['label']}: HTTP {e.code}")
            if e.code == 404:
                no[str(pid)] = today.isoformat()
            continue
        except Exception as e:
            bad.append(f"- {c['label']}: {str(e)[:120]}")
            continue
        first = first or {k: (v if not isinstance(v, list) else v[:3]) for k, v in d.items()}
        if not plain(d) or not same_name(d, c):
            bad.append(f"- {c['label']}: answered with {str(d.get('name'))[:60]}, not used")
            no[str(pid)] = today.isoformat()
            continue
        g, thin = read(d, rate)
        keep = {}
        for k, v in g.items():
            old = c["g"].get(k)
            if old and (v > 3 * old or v < old / 3):
                held.append(f"- {c['label']} {k}: was A${old:,}, PokeInvest says A${v:,}; kept the old value [{d.get('name')}]({d.get('page_url') or ''})")
            else:
                keep[k] = v
        if not keep:
            bad.append(f"- {c['label']}: no usable sales")
            no[str(pid)] = today.isoformat()
            continue
        c["g"].update(keep)
        c["thin"] = sorted(({t for t in c.get("thin") or [] if t not in keep}) | {t for t in thin if t in keep} | out_of_order(c["g"]))
        c["checked"], c["src"], c["pi"] = today.isoformat(), f"PokeInvest {today.isoformat()} (sold-price medians)", d.get("page_url") or ""
        if new:
            data["cards"].append(c)
        done.append(f"- {c['label']}: " + ", ".join(f"{k} A${v:,}" for k, v in keep.items()))
        time.sleep(1)
    if key:
        m = state.setdefault("months", {})
        m[today.isoformat()[:7]] = m.get(today.isoformat()[:7], 0) + calls
        state["months"] = dict(sorted(m.items())[-3:])
    else:
        state["keyless"] = {today.isoformat(): (state.get("keyless") or {}).get(today.isoformat(), 0) + calls}
    state.update(at=datetime.now(timezone.utc).isoformat(timespec="minutes"), last=len(done), key=bool(key), note=note)
    json.dump(state, open(P("pi_state.json"), "w", encoding="utf-8"), indent=1)
    if done:
        data["updated"] = today.isoformat()
        json.dump(data, open(P("values.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    md = [f"# PokeInvest prices {today}", f"{len(done)} cards priced with {calls} calls ({'free key' if key else 'no key: 10 calls a day at most'}); {max(0, len(jobs) - calls)} more waiting. US$1 = A${rate} ({src})."
          + (f" Stopped early: {note}." if note else ""), "Prices by [PokeInvest](https://www.pokeinvest.io).", ""]
    for h, L in (("Priced", done), ("Big jumps not written", held), ("Not used", bad)):
        if L:
            md += [f"## {h}"] + L + [""]
    open(P("pi_prices.md"), "w", encoding="utf-8").write("\n".join(md))
    print("\n".join(md)[:3000])
    if first and os.environ.get("PI_SHOW"):
        print("sample answer:", json.dumps(first)[:2500])


if __name__ == "__main__":
    main()
