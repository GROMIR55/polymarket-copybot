import json, time, sys, os, concurrent.futures as cf, urllib.request, urllib.parse
B="https://data-api.polymarket.com/v2"
OUT=os.path.expanduser("~/projects/polymarket-copy/data"); os.makedirs(OUT,exist_ok=True)
def get(path, **p):
    url=f"{B}/{path}?"+urllib.parse.urlencode(p)
    for i in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url,headers={"User-Agent":"pm-analytics"}),timeout=30) as r: return json.load(r)
        except Exception as e:
            time.sleep(2*(i+1))
    return {"data":[],"pagination":{}}
def paged(path, cap, **p):
    out=[]; cur=None
    while len(out)<cap:
        q=dict(p, limit=min(1000,cap-len(out)))
        if cur: q["cursor"]=cur
        d=get(path,**q); out+=d.get("data",[])
        pg=d.get("pagination",{}); cur=pg.get("next_cursor")
        if not pg.get("has_more") or not cur: break
    return out
# 1. candidates
cands={}
for tp in ["week","month","all"]:
    for cat in [None,"politics","sports","crypto"]:
        p=dict(time_period=tp,sort_by="PNL",limit=150)
        if cat: p["category"]=cat
        for x in get("leaderboard",**p).get("data",[]):
            cands.setdefault(x["user_id"],{"name":x["user_name"],"src":[]})["src"].append(f"{tp}/{cat or 'all'}#{x['rank']}")
print("candidates",len(cands),flush=True)
def one(u):
    fn=f"{OUT}/{u}.json"
    if os.path.exists(fn): return
    r={"user":u,**cands[u]}
    for tp in ["day","week","month","all"]:
        r["lb_"+tp]=get("leaderboard",time_period=tp,user=u).get("data")
    r["closed"]=paged("positions",5000,user=u,status="CLOSED",sort_by="TIMESTAMP")
    r["open"]=paged("positions",3000,user=u,status="OPEN",sort_by="TIMESTAMP")
    r["trades"]=paged("trades",1000,user=u)
    json.dump(r,open(fn,"w"))
with cf.ThreadPoolExecutor(6) as ex:
    for i,_ in enumerate(ex.map(one,list(cands))):
        if i%25==0: print(i,flush=True)
print("done")
