#!/usr/bin/env python3
"""Keeps values.json (the card values behind the feed's "under value" flags) current.

Each run re-reads the PriceCharting page of up to MAX_REFRESH cards whose values are older than STALE_DAYS,
and rewrites their A$ values at today's exchange rate:
  - Raw, PSA 7, PSA 8, PSA 9, PSA 10 = median of the last 90 days' sales when there are 3+ (the last 30 days when lower),
    otherwise PriceCharting's average (that grade is listed in the card's "thin" field)
  - the card's PriceCharting page is saved in "pc" so later runs go straight to it
Safety: only rows that came from PriceCharting or the Finder's benchmarks are refreshed (hand-researched rows,
e.g. "eBay sold" or "Scrydex", are left alone), and a new value more than 3x or under a third of the old one
is not written: it is listed in values_check.md instead, since that usually means a wrong match.
"""
import json, os, re, sys, time, urllib.parse
from datetime import date, datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pc_prices import usd_aud, Blocked  # noqa: E402
from pc_more import find_card, read_page, value  # noqa: E402

MAX_REFRESH = int(os.environ.get("VALUES_MAX", "50"))
STALE_DAYS = 6
AUTO_SRC = re.compile(r"^(Finder benchmark|PriceCharting|PokeInvest)", re.I)
# PSA 4-6 are read too (from PriceCharting's full price guide; they have no sales list there, so they're marked thin):
# they let enrich.py judge Excellent / Lightly Played raw copies as slab plays
GRADES = [("Raw", "raw"), ("PSA 4", "g4"), ("PSA 5", "g5"), ("PSA 6", "g6"), ("PSA 7", "g7"), ("PSA 8", "g8"), ("PSA 9", "g9"), ("PSA 10", "g10")]


def card_of(e):
    keys = [w for k in e.get("keys", []) for w in k.lower().split()]
    words = [w.lower() for w in e.get("words", [])]
    name = [w for w in words if w not in keys] or words
    n = e["num"]
    if n.lower().startswith("no."):
        num, tot = n[3:], None
    elif "/" in n:
        num, tot = n.split("/", 1)
    else:
        num, tot = n, None
    label = e["label"]
    q = re.sub(r"\b(\w+)\s*/\s*[\w-]+\b", r"\1", label)
    q = re.sub(r"\b1st\s+ed\b\.?", "1st edition", q, flags=re.I)
    q = re.sub(r"\bno\.\s*", "", q, flags=re.I)
    if e.get("rev") and "reverse" not in q.lower():
        q += " reverse holo"
    return {"title": label, "name": name, "num": num, "tot": tot, "jp": e.get("lang") == "JP",
            "rev": bool(e.get("rev")), "first": bool(e.get("first")), "sl": bool(e.get("sl")),
            "keys": keys, "query": q}


def in_use(cards):
    """(ids whose value a live listing uses, ids with a live copy at up to 1.3x that value): where a wrong price would matter."""
    live, near = set(), set()
    try:
        from enrich import SLAB, Values
        V = Values(cards)
        for f in ("listings.json", "stores.json"):
            for x in json.load(open(os.path.join(HERE, f), encoding="utf-8")).get("items", []):
                t = x.get("title") or ""
                if x.get("country") in ("US", "GB", "UK", "CA"):
                    continue
                hit = V.find(t, not SLAB.search(t))
                if not hit:
                    continue
                live.add(hit[0].get("id"))
                try:
                    if float(x.get("price") or 0) <= 1.3 * hit[2]:
                        near.add(hit[0].get("id"))
                except (TypeError, ValueError):
                    pass
    except Exception as e:
        print("values refresh: couldn't tell which cards are in use:", str(e)[:120], file=sys.stderr)
    return live, near


def main():
    path = os.path.join(HERE, "values.json")
    data = json.load(open(path, encoding="utf-8"))
    rate, rate_src = usd_aud()
    today = date.today().isoformat()
    stale = (date.today() - timedelta(days=STALE_DAYS)).isoformat()
    # Cards the last summary flagged as probably wrong are looked at again after 3 days, not every day.
    try:
        sus = {c.get("id") for c in json.load(open(os.path.join(HERE, "values_suspect.json"), encoding="utf-8")).get("cards", [])}
    except Exception:
        sus = set()
    # raw priced well above both PSA 8 and PSA 9 before 28 Dec 2026: probably sealed copies in the raw price, so look again once
    sus |= {c.get("id") for c in data["cards"] if c.get("checked", "") < "2026-12-28"
            and (c["g"].get("Raw") or 0) > 1.3 * max(c["g"].get("PSA 8") or 0, c["g"].get("PSA 9") or 0) > 0}
    recent = (date.today() - timedelta(days=3)).isoformat()
    todo = [e for e in data["cards"] if e.get("lang") in ("EN", "JP") and AUTO_SRC.search(e.get("src", ""))
            and (e.get("checked", "") < stale or (e.get("id") in sus and e.get("checked", "") < recent))]
    # PriceCharting only answers about 80 to 120 lookups a day, so they go where they matter:
    #   0 cards about to be recommended (best.json), 1 cards with a live copy near its value, 2 other cards with a live copy, 3 the rest.
    # Oldest first within each; a lower group moves up once its price is very old, so nothing is forgotten.
    # (Until 28 Dec 2026, about 700 cards that have no PSA 6 price went first every day, and nearly every lookup went on cards checked that week.)
    try:
        best = json.load(open(os.path.join(HERE, "best.json"), encoding="utf-8"))
        short = {re.sub(r"\s+", " ", b.get("lab") or "")[:80] for k in ("buys", "auctions", "offers") for b in best.get(k, [])}
    except Exception:
        short = set()
    live, near = in_use(data["cards"])
    day = date.today()

    def order(e):
        try:
            age = (day - date.fromisoformat(e.get("checked", ""))).days
        except ValueError:
            age = 99
        i = e.get("id")
        group = 0 if re.sub(r"\s+", " ", e["label"])[:80] in short or i in sus else 1 if i in near else 2 if i in live else 3
        wait = (0, 0, 35, 90)[group]                    # days a lower group stands back
        return (0 if group == 0 else 1, -(age - wait), group, str(i))
    todo.sort(key=order)
    due = [e for e in todo if e.get("id") in near]
    print(f"values refresh: {len(todo)} older than {STALE_DAYS} days; {len(due)} of them have a live copy near their value, oldest {min((e.get('checked', '') for e in due), default='-')}")
    hand = [e["label"] for e in data["cards"] if e.get("id") in sus and not AUTO_SRC.search(e.get("src", ""))]
    done, errors, checks, blocked, in_a_row = 0, [], [], 0, 0
    for e in todo[:MAX_REFRESH]:
        c = card_of(e)
        try:
            url, page = find_card(c, ref=e.get("pc"))
            info = read_page(page)
        except Blocked:
            blocked += 1          # not the card's fault: leave "checked" alone so it is retried
            in_a_row += 1
            if in_a_row >= 4:
                break             # the site has had enough for now: stop asking until the next run
            time.sleep(1.5)
            continue
        except Exception as ex:
            errors.append(f"- {e['label']}: {str(ex)[:160]}")
            e["checked"] = today  # try again after STALE_DAYS, not every run
            time.sleep(1.5)
            continue
        in_a_row = 0
        thin, new = [], {}
        for g, k in GRADES:
            usd, note = value(info, k)
            if not usd:
                continue
            aud = round(usd * rate)
            old = e["g"].get(g)
            # a raw price that falls because sealed copies were left out is the right one, so it is written
            unsealed = g == "Raw" and note.get("boxed") and not note.get("thin") and old and aud < old
            if old and not unsealed and (aud > old * 3 or aud < old / 3):
                checks.append(f"- {e['label']} {g}: was A${old}, PriceCharting now A${aud} — kept the old value; "
                              f"check the match [{info['name']}]({url})")
                continue
            new[g] = aud
            if note.get("thin"):
                thin.append(g)
        e["g"].update(new)
        e["pc"] = urllib.parse.urlparse(url).path
        e["checked"] = today
        e["thin"] = thin
        e["src"] = f"PriceCharting {today} (recent sales median where 3+ sales)"
        done += 1
        time.sleep(1.5)
    data["updated"] = today
    data["rate"] = {"usd_aud": rate, "source": rate_src}
    json.dump(data, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    left = max(0, len(todo) - MAX_REFRESH)
    md = [f"# Card value refresh {today}", f"{done} cards refreshed at US$1 = A${rate}; {left} still due."
          + (f" ⚠️ PriceCharting refused {blocked} lookups; those cards keep their old values and will be retried." if blocked else ""), ""]
    if checks:
        md += ["## Big jumps not written (check the match)"] + checks + [""]
    if hand:
        md += ["## Flagged as probably wrong, but hand-researched (not refreshed automatically)"] + [f"- {h}" for h in hand] + [""]
    if errors:
        md += ["## Not found on PriceCharting"] + errors + [""]
    open(os.path.join(HERE, "values_check.md"), "w", encoding="utf-8").write("\n".join(md))
    print(f"values refresh: {done} refreshed, {len(checks)} big jumps held back, {len(errors)} not found, {left} still due")


if __name__ == "__main__":
    main()
