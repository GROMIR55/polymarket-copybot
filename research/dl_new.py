import json, os, concurrent.futures as cf, csv
os.chdir(os.path.expanduser("~/projects/polymarket-copy"))
exec(open("collect.py").read().split("# 1. candidates")[0])
sel=json.load(open("scan_sel.json"))
meta={r["user"]:r for r in csv.DictReader(open("scan_lb.csv"))}
def one(u):
    fn=f"{OUT}/{u}.json"
    if os.path.exists(fn): return
    r={"user":u,"name":meta[u]["name"],"src":["scan_lb:"+meta[u]["best_list"]]}
    for tp in ["day","week","month","all"]:
        r["lb_"+tp]=get("leaderboard",time_period=tp,user=u).get("data")
    r["closed"]=paged("positions",3000,user=u,status="CLOSED",sort_by="TIMESTAMP")
    r["open"]=paged("positions",1500,user=u,status="OPEN",sort_by="TIMESTAMP")
    r["trades"]=paged("trades",1000,user=u)
    json.dump(r,open(fn,"w"))
with cf.ThreadPoolExecutor(8) as ex:
    for i,_ in enumerate(ex.map(one,sel)):
        if i%10==0: print(i,flush=True)
print("done")
