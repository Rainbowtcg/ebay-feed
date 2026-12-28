"""Phone alert for the auction and Buy now sweeps: only finds that passed every check, once each, at most 5 at a time.
Remembers what it sent in sweeps_seen.json. Read only: it never bids, buys or contacts anyone."""
import json, os, subprocess, sys
from datetime import datetime, timedelta, timezone

from bestbuys import load, save

MIN_GAP, MAX_PRICE = 30, 1000


def main():
    now = datetime.now(timezone.utc)
    seen = load("sweeps_seen.json", {})
    A, B, new = load("auctions.json", {}), load("bins.json", {}), {}
    soon = (now + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M")
    for f in A.get("items", []) + A.get("nobid", []):
        if f["tier"] == 1 and (f.get("ends") or "") > soon and f["gap"] >= MIN_GAP and f["open"] <= MAX_PRICE:
            new[f["id"]] = (f, f"auction at A${f['open']:,} delivered, {f.get('bids') or 'no'} bids")
    for f in B.get("items", []):
        if f["tier"] == 1 and (f["gap"] >= MIN_GAP or f.get("grade")) and f["pl"] <= MAX_PRICE:
            new[f["id"]] = (f, f"Buy It Now, A${f['pl']:,} delivered")
    top = sorted((v for k, v in new.items() if k not in seen), key=lambda v: -v[0]["gap"])[:5]
    if "--seed" in sys.argv:
        top_ids, top = list(new), []
    else:
        top_ids = [f["id"] for f, _ in top]
    if top and os.environ.get("ALERT_ISSUE") == "1":
        body = f"@{os.environ.get('ALERT_MENTION', 'Rainbowtcg')} Passed every automatic check. Look at the photos and recent sales first.\n\n" + "\n".join(
            f"- **{f['t']}** ({f['g']}, {f['s']}): {how}, against a fair price of A${f['fair']:,}  \n  {f['u']}" for f, how in top)
        r = subprocess.run(["gh", "issue", "create", "--title", f"Sweep find: {top[0][0]['t'][:60]}" + (f" +{len(top) - 1} more" if len(top) > 1 else ""), "--body", body], capture_output=True, text=True, timeout=120)
        print(r.stdout.strip() or r.stderr.strip())
        if r.returncode:
            return                                          # not sent: try again next time
    day = now.strftime("%Y-%m-%d")
    seen.update({i: day for i in top_ids})
    old = (now - timedelta(days=60)).strftime("%Y-%m-%d")
    save("sweeps_seen.json", {k: v for k, v in seen.items() if v >= old})
    print(f"sweep alert: {len(new)} good finds live, {len(top)} new")


if __name__ == "__main__":
    main()
