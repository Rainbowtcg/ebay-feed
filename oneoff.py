import json,re,time,urllib.request,urllib.robotparser,os,sys
import ebay_search as es
C=json.load(open("cards.json"));os.makedirs("out/img",exist_ok=True)
UA={"User-Agent":"Mozilla/5.0 (personal collection price guide; github.com/Rainbowtcg/ebay-feed)"}
def raw(u,h=UA):
    return urllib.request.urlopen(urllib.request.Request(u,headers=h),timeout=40).read()
for c in C:
    for j,i in enumerate([c["img"]]+c["img2"]):
        f=f"out/img/{c['k']:03d}{'b' if j else ''}.jpg"
        if os.path.exists(f): continue
        try: open(f,"wb").write(raw(i+("&" if "?" in i else "?")+"width=1100&format=jpg"))
        except Exception as e: print("img",c["k"],e)
        time.sleep(.2)
print("images done")
# trend site
tct={}
try:
    B="https://www.tradingcardtrends.com";rp=urllib.robotparser.RobotFileParser();txt=raw(B+"/robots.txt").decode();print(txt[:400]);rp.parse(txt.splitlines())
    if rp.can_fetch(UA["User-Agent"],B+"/card/x"):
        bad=0
        for c in C:
            s,n=c["pc"].split("/")[2:];slug=re.sub(r"-+","-",re.sub(r"[&'.]","",f"{n}-{s}"))
            try:
                h=raw(f"{B}/card/{slug}").decode("utf8","ignore");tct[c["k"]]=[slug,re.sub(r"\s+"," ",re.sub(r"<[^>]+>"," ",re.sub(r"(?s)<(script|style).*?</\1>","",h)))[:3500]]
            except Exception as e:
                tct[c["k"]]=[slug,"ERR "+str(e)];bad+=1
                if "403" in str(e) or "429" in str(e): print("refused",c["k"]);break
            time.sleep(1.2)
        print("tct",len(tct),"bad",bad)
except Exception as e: print("tct",e)
json.dump(tct,open("out/tct.json","w"),ensure_ascii=False,indent=0)
pi={};n=0
for t in dict.fromkeys(c["tid"] for c in C if c["tid"]):
    try:
        n+=1;pi[t]=json.loads(raw("https://www.pokeinvest.io/api/prices/"+str(t),{**UA,"Accept":"application/json","X-API-Key":os.environ["POKEINVEST_KEY"].strip()}))
    except Exception as e:
        pi[t]={"err":str(e)}
        if any(x in str(e) for x in("401","403","429")): print("pi stop",e);break
    time.sleep(1)
print("pi calls",n);json.dump({"calls":n,"d":pi},open("out/pi.json","w"),ensure_ascii=False,indent=0)
