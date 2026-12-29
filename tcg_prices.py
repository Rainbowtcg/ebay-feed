#!/usr/bin/env python3
"""TCGplayer market prices for raw cards (English and Japanese Pokemon), from tcgcsv.com's daily copy of TCGplayer's API.

TCGplayer gives one market price per card and printing (Normal / Holofoil / Reverse Holofoil / 1st Edition ...), not per
condition, so it's read as a Near Mint raw price. It's a second opinion next to PriceCharting's NM raw price: enrich.py
uses the lower of the two, and TCGplayer alone for raw cards PriceCharting has no value for. Graded values stay
PriceCharting's (TCGplayer has none).

Writes tcg.json: {"generated", "rate", "cards": [[num, name, set, printing, US$ market, A$, lang, productId], ...]}
  num  = the card number as the feed writes it (4/102, 81/SM-P, SM210, XY121), lang = EN / JP
Only singles with a card number and a market price of US$3+ are kept (cheaper cards aren't worth judging).
Read-only: tcgcsv.com is a free public mirror; requests are spaced politely.
"""
import json, os, re, sys, time, urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pc_prices import usd_aud  # noqa: E402

BASE = "https://tcgcsv.com/tcgplayer"
CATS = {3: "EN", 85: "JP"}       # Pokemon, Pokemon Japan
MIN_USD = 3.0
PAUSE = 0.6
UA = {"User-Agent": "Mozilla/5.0 (personal collection price guide; github.com/Rainbowtcg/ebay-feed)"}
MAX_SECS = int(os.environ.get("TCG_SECS", str(13 * 60)))
NAMES = os.path.join(HERE, "tcg_names.json")   # productId -> [number, name], refreshed weekly (products rarely change)
NAMES_DAYS = 7
RULES = 2          # raise when norm_num learns new number styles: every set is then re-read once
TOTALS = {"Supreme Victors": 147}      # sets TCGplayer numbers without the "/total"


def get_json(url, tries=4):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(12 * (i + 1))   # tcgcsv answers 401 when asked too fast: back off and retry


def norm_num(n, group=""):
    """TCGplayer's number -> the feed's form: '004/102' -> '4/102', '081/SM-P' -> '81/SM-P', 'SWSH013' -> 'SWSH13'."""
    n = (n or "").strip().upper().replace(" ", "")
    m = re.match(r"^0*(\d{1,3}[A-Z]?)/0*(\d{1,3})$", n)
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    m = re.match(r"^([A-Z]{1,3})0*(\d{1,3})/([A-Z]{1,3})0*(\d{1,3})$", n)      # Radiant Collection RC31/RC32, TG05/TG30
    if m:
        return f"{m.group(1)}{m.group(2)}/{m.group(3)}{m.group(4)}"
    m = re.match(r"^0*(\d{1,3})/([A-Z]{1,4}-?P)$", n)
    if m:
        code = m.group(2) if m.group(2).endswith("-P") else m.group(2)[:-1] + "-P"
        return f"{int(m.group(1))}/{code}"
    m = re.match(r"^([A-Z]{2,4})0*(\d{1,3})$", n)
    if m:
        return f"{m.group(1)}{int(m.group(2))}"
    m = re.match(r"^([A-Z?!])/0*(\d{1,3})$", n)      # Unown letters K/28
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    m = re.match(r"^0*(\d{1,3}[A-Z]?)$", n)      # a bare number: only means something inside its set, so it's marked with #
    if m:
        return (f"{m.group(1)}/{TOTALS[group]}" if group in TOTALS else f"#{m.group(1)}")
    return ""


def main():
    t0 = time.time()
    rate, rate_src = usd_aud()
    try:
        cache = json.load(open(NAMES, encoding="utf-8"))
    except Exception:
        cache = {"groups": {}}
    today = datetime.now(timezone.utc).date()
    out, n_groups, errors = [], 0, []
    only = set(sys.argv[1].split(",")) if len(sys.argv) > 1 else set()   # "tcg_prices.py 1729,1465": just these sets, the rest kept
    for cat, lang in CATS.items():
        try:
            groups = get_json(f"{BASE}/{cat}/groups").get("results", [])
        except Exception as ex:
            errors.append(f"{cat} groups: {ex}")
            continue
        for g in groups:
            if time.time() - t0 > MAX_SECS:
                errors.append("stopped at the time limit; the rest of the sets are kept from the last run")
                break
            gid, gname = g.get("groupId"), g.get("name") or ""
            if only and str(gid) not in only:
                continue
            key = f"{cat}:{gid}"
            cg = cache["groups"].get(key)
            try:
                if not cg or cg.get("v", 1) < RULES or (not cg["names"] and not cg.get("rc")) or cg.get("day", "") < str(today.fromordinal(today.toordinal() - NAMES_DAYS)):
                    prods = get_json(f"{BASE}/{cat}/{gid}/products").get("results", [])
                    time.sleep(PAUSE)
                    names, odd = {}, []
                    for p in prods:
                        ext = {e.get("name"): e.get("value") for e in (p.get("extendedData") or [])}
                        num = norm_num(ext.get("Number"), gname)
                        if ext.get("Number") and not num:
                            odd.append(ext["Number"])
                        if num:
                            names[str(p["productId"])] = [num, p.get("cleanName") or p.get("name") or ""]
                    cg = cache["groups"][key] = {"day": str(today), "names": names, "v": RULES}
                    if odd:
                        cg["odd"] = odd[:12]
                    if not names:
                        cg["rc"] = 1      # really has no numbered cards (sets cached before RC/TG numbers were understood are re-read)
                if not cg["names"]:
                    continue          # sealed-only sets: no singles to price
                prices = get_json(f"{BASE}/{cat}/{gid}/prices").get("results", [])
                time.sleep(PAUSE)
            except Exception as ex:
                errors.append(f"{gname}: {str(ex)[:80]}")
                continue
            n_groups += 1
            info = {int(k): tuple(v) for k, v in cg["names"].items()}
            for pr in prices:
                pid, m = pr.get("productId"), pr.get("marketPrice")
                if pid in info and m and m >= MIN_USD:
                    num, name = info[pid]
                    out.append([num, name, gname, pr.get("subTypeName") or "", round(m, 2), round(m * rate), lang, pid])
    old = {}
    if (errors or only) and os.path.exists(os.path.join(HERE, "tcg.json")):
        # a partial run: keep last run's cards for the sets this run didn't reach
        try:
            prev = json.load(open(os.path.join(HERE, "tcg.json"), encoding="utf-8"))
            got = {(c[2], c[6]) for c in out}
            old = [c for c in prev.get("cards", []) if (c[2], c[6]) not in got]
            out += old
        except Exception:
            pass
    json.dump(cache, open(NAMES, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    if not out:
        print("tcg prices: nothing fetched; tcg.json left as it was", errors[:3])
        return
    json.dump({"generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M+00:00"), "rate": rate, "rate_src": rate_src,
               "groups": len({(c[2], c[6]) for c in out}) if only else n_groups, "errors": errors[:20], "cards": out},
              open(os.path.join(HERE, "tcg.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(f"tcg prices: {len(out)} card prices from {n_groups} sets ({len(errors)} problems)")


if __name__ == "__main__":
    main()
