import json,os,time,urllib.request
R={}
for k,i in json.load(open("hist.json")):
    try: R[k]=json.loads(urllib.request.urlopen(urllib.request.Request("https://www.pokeinvest.io/api/price-history/"+i,headers={"Accept":"application/json","User-Agent":"Mozilla/5.0 (personal collection price guide; github.com/Rainbowtcg/ebay-feed)","X-API-Key":os.environ["POKEINVEST_KEY"].strip()}),timeout=40).read())
    except Exception as e:
        R[k]={"err":str(e)}
        if any(x in str(e) for x in("401","403","429")): break
    time.sleep(1)
json.dump(R,open("out/hist.json","w"));print("calls",len(R))
