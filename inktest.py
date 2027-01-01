import os, json, re
from datetime import datetime, timezone
import ebay_search as es, soccerwatch as s
who = s.players()
for p in who: p["slab"] = [x * 1.6 for x in p["slab"]]; p["auto"] = [x * 1.3 for x in p["auto"]]
for f in sorted(s.ebay({}, who, ["AU", "JP", "CN"], datetime.now(timezone.utc)), key=lambda f: s.ORDER[f["ink"]]): print(f["t"], "\n", f["line"])
tok = es.token(os.environ["EBAY_CLIENT_ID"], os.environ["EBAY_CLIENT_SECRET"])
print("=====")
for x in json.load(open("listings.json"))["items"]:
    if s.AUTO.search(x["title"]) and s.classify(x["title"], who):
        try:
            it = es.get_item(tok, x["id"]); a = es.aspects(it)
            d = re.sub(r"<[^>]+>", " ", it.get("description") or "")
            print(x["id"], "|", {k: v for k, v in a.items() if "auto" in k or "sign" in k}, "|", s.words(d), "|", s.ink(x["title"], d, a.get("autograph format", "")), x["title"][:70])
        except Exception as e: print(x["id"], str(e)[:60])
