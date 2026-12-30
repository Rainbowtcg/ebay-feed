import json,re,time,urllib.request,html,sys
import os; os.makedirs("out",exist_ok=True)
B="https://urbanempirecollectables.com"
def get(u):
    for k in range(4):
        try: return json.load(urllib.request.urlopen(urllib.request.Request(u,headers={"User-Agent":"Mozilla/5.0 (personal collection price guide; github.com/Rainbowtcg/ebay-feed)"}),timeout=40))
        except Exception as e: print(u,e); time.sleep(5*(k+1))
    return {}
P={}
for c in ("","/collections/pokemon-singles","/collections/pokemon-1","/collections/graded-cards"):
    for p in range(1,60):
        d=get(f"{B}{c}/products.json?limit=250&page={p}").get("products") or []
        n=len(P)
        for x in d: P[x["id"]]=x
        print(c,p,len(d),len(P)-n)
        if len(d)<250: break
        time.sleep(1.5)
out=[]
for x in P.values():
    v=x["variants"]
    out.append({"t":x["title"],"h":x["handle"],"type":x.get("product_type"),"tags":x.get("tags"),"upd":x["updated_at"][:10],"pub":(x.get("published_at")or"")[:10],
     "v":[[a["title"],a["price"],a["available"],a.get("compare_at_price")] for a in v],"img":[[i["src"],i.get("width"),i.get("height")] for i in x["images"]],
     "b":html.unescape(re.sub(r"\s+"," ",re.sub(r"<[^>]+>"," ",x.get("body_html") or "")))[:1500]})
json.dump(out,open("out/urban.json","w"),ensure_ascii=False,indent=0);print(len(out))
