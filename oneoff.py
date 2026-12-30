import json,os,re,sys,time,urllib.parse,urllib.request
import ebay_search as es, quota
from enrich import TcgPrices,SLAB
from bins import page
tok=es.token(os.environ["EBAY_CLIENT_ID"],os.environ["EBAY_CLIENT_SECRET"])
MAX=min(300,quota.spare(tok,"one-off",300)); print("max",MAX)
if MAX<60: sys.exit("saving calls")
Q=['"sun & moon","sun moon","guardians rising","burning shadows"','"crimson invasion","ultra prism","forbidden light"','"celestial storm","lost thunder","team up"','"unbroken bonds","unified minds","cosmic eclipse"','"hidden fates","shining legends","dragon majesty"','"shining fates","vivid voltage","champions path"','"rebel clash","darkness ablaze","battle styles"','"chilling reign","evolving skies","fusion strike"','"brilliant stars","astral radiance","lost origin"','"silver tempest","crown zenith","pokemon go"','"paldea evolved","obsidian flames","paradox rift"','"paldean fates","temporal forces","twilight masquerade"','"shrouded fable","stellar crown","surging sparks"','"prismatic evolutions","journey together"','"destined rivals","black bolt","white flare"','"mega evolution","phantasmal flames"','"ascended heroes","perfect order","chaos rising"','"alt art","alternate art"','"trainer gallery","galarian gallery"','"rainbow rare","hyper rare"','"illustration rare",sir','"full art"','gx','vmax,vstar','"pop series",prerelease,"pre-release"','league,championship,staff,winner','"prize pack","play pokemon"','"burger king",mcdonalds,"trainer kit","double crisis"','"build-a-bear","toys r us",gamestop,"eb games"','"reverse holo"','promo']
T=TcgPrices(json.load(open('tcg.json')))
bad=re.compile(r"\blp\b|\bmp\b|played|damag|\bdmg\b|creas|\blots?\b|bundle|choose|pick|proxy|custom|jumbo|oversize|\bcode\b|sleeve|\bpacks?\b(?! series)|\bbox\b|\btin\b|\bdeck\b|japan|\bjpn?\b|chinese|korean|thai|indones|german|french|italian|spanish|portug|playset|\bx ?\d\b|metal|gold plated|sticker|topps",re.I)
items={};calls=0;live=[f"pokemon ({q})" for q in Q]
for k in range(10):
    for q in list(live):
        if calls>=MAX-110: break
        try: r=page(tok,q,200*k)
        except Exception as e:
            print("fail",q[:40],e); live.remove(q); continue
        calls+=1; its=r.get("itemSummaries") or []
        for i in its: items[i.get("legacyItemId") or i["itemId"].split("|")[1]]=i
        if len(its)<200: live.remove(q)
print(len(items),calls,len(live))
rows=[]
for i,it in items.items():
    t=it.get("title") or ""
    if bad.search(t) or es.reprint_hit(t) or it.get("itemGroupHref") or it.get("itemGroupType"): continue
    g=re.search(r"\b(psa|cgc|bgs|tag|ace)\W{0,3}(?:gem mint |mint |pristine )?(10|9\.5|9|8\.5|8)\b",t,re.I); slab=bool(SLAB.search(t)) or bool(g)
    if slab and not g: continue
    try: h=T.find(t)
    except Exception: h=None
    if not h: continue
    v=h[0]; pr=float(it["price"]["value"]); sh=((it.get("shippingOptions") or [{}])[0].get("shippingCost") or {}).get("value"); pl=pr+float(sh or 0)
    lim=0.66 if not slab else (1.25 if g[2] in("10","9.5") else 0.85)
    if v<35 or pl>lim*v: continue
    rows.append({"id":i,"t":t,"g":g and g[0],"v":v,"lab":h[1],"pl":round(pl,2),"sh":sh,"s":it["seller"]["username"],"fb":it["seller"].get("feedbackPercentage"),"n":it["seller"].get("feedbackScore"),"bo":"BEST_OFFER" in it["buyingOptions"],"img":(it.get("image")or{}).get("imageUrl"),"made":it.get("itemCreationDate")})
print("rows",len(rows)); rows.sort(key=lambda r:-min(r["v"]-r["pl"],150)*(1 if r["pl"]>0.3*r["v"] else .3))
for r in rows[:MAX-calls-5]:
    try:
        d=es.get_item(tok,r["id"]); a=es.aspects(d); r["cond"]=a.get("card condition") or next((str(b) for x,b in a.items() if "condition" in x),""); r["asp"]={x:a.get(x) for x in("set","card number","language","card name","finish")}
        r["imgs"]=[re.search(r"/g/([^/]+)/",x.get("imageUrl","")) and re.search(r"/g/([^/]+)/",x["imageUrl"])[1] for x in [d.get("image")or{}]+(d.get("additionalImages")or[])]
        r["desc"]=es.page_text(d)[:300]
    except Exception as e: r["cond"]="ERR "+str(e)[:40]
json.dump(rows,open("oneoff.json","w"),indent=0)
