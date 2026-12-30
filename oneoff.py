import json,re,time,os,sys
import ebay_search as es, quota
from feedlib import land_aud,landed_aud
import urllib.request,urllib.parse
M=json.load(open("more.json"));R={"p":{},"s":{},"q":{},"calls":0}
def g(u,key=True):
    h={"Accept":"application/json","User-Agent":"Mozilla/5.0 (personal collection price guide; github.com/Rainbowtcg/ebay-feed)"}
    if key: h["X-API-Key"]=os.environ["POKEINVEST_KEY"].strip();R["calls"]+=1
    time.sleep(1)
    try: return json.loads(urllib.request.urlopen(urllib.request.Request("https://www.pokeinvest.io/api/"+u,headers=h),timeout=40).read())
    except Exception as e: return {"err":str(e)}
for k,q in M["q"].items(): R["q"][k]=g("search?q="+urllib.parse.quote(q),False)
for k,i in M["ids"]: R["p"][k]=g("prices/"+i)
for k,i in M["sales"]: R["s"][k]=g("sales/"+i)
json.dump(R,open("out/more2.json","w"),ensure_ascii=False,indent=0);print("pi",R["calls"])
C=json.load(open("cards.json"))
tok=es.token(os.environ["EBAY_CLIENT_ID"],os.environ["EBAY_CLIENT_SECRET"])
sp=quota.spare(tok,"one-off",260);print("spare",sp)
if sp<160: print("saving calls");sys.exit(0)
out={};n=0
for c in C:
    rx=re.compile(c["rx"] if re.search(r"[|\\ ]",c["rx"]) else rf"(?<!\d)0*{c['rx']}(?!\d)",re.I);rows=[]
    for w in (["AU","JP"]+(["CN"] if c["slab"] else []) if c["jp"] else ["AU"]):
        try: r=es.search(tok,c["q"],w)
        except Exception as e: print(c["k"],w,e);continue
        n+=1
        for it in r.get("itemSummaries") or []:
            t=it.get("title") or ""
            if not rx.search(t): continue
            o=it.get("buyingOptions") or [];auc="AUCTION" in o and "FIXED_PRICE" not in o
            pr=(it.get("currentBidPrice") if auc else None) or it.get("price") or {}
            sh=(it.get("shippingOptions") or [{}])[0].get("shippingCost") or {}
            x={"price":pr.get("value"),"currency":pr.get("currency"),"post":sh.get("value"),"postCurrency":sh.get("currency"),"options":o,"country":(it.get("itemLocation") or {}).get("country")}
            p=land_aud(x)
            if not p: continue
            rows.append({"id":it.get("legacyItemId"),"t":t,"pl":round(landed_aud(x,p),2),"pr":pr.get("value"),"cur":pr.get("currency"),"post":sh.get("value"),"o":o,"end":it.get("itemEndDate") if auc else None,"cc":x["country"],"cond":it.get("condition"),"s":(it.get("seller") or {}).get("username"),"fb":(it.get("seller") or {}).get("feedbackPercentage"),"n":(it.get("seller") or {}).get("feedbackScore"),"img":(it.get("image") or {}).get("imageUrl"),"grp":bool(it.get("itemGroupHref"))})
        time.sleep(.15)
    rows.sort(key=lambda r:r["pl"]);out[c["k"]]=rows
    print(c["k"],len(rows),rows[0]["pl"] if rows else None)
json.dump(out,open("out/ebay.json","w"),ensure_ascii=False,indent=0);print("calls",n)
