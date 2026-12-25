import json, time, os, csv, urllib.request, urllib.parse
from multiprocessing.pool import ThreadPool
B="https://data-api.polymarket.com/v2"
D=os.path.expanduser("~/projects/polymarket-copy/data")
CATS=[None,"politics","sports","crypto","economics","culture","tech","finance","weather","mentions","esports"]
def get(**p):
    url=f"{B}/leaderboard?"+urllib.parse.urlencode(p)
    for i in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url,headers={"User-Agent":"pm-analytics"}),timeout=30) as r: return json.load(r)
        except Exception as e:
            time.sleep(2*(i+1))
    return None
def scan(job):
    tp,cat=job; rows=[]; cur=None
    while len(rows)<5000:
        p=dict(time_period=tp,sort_by="PNL",limit=500)
        if cat: p["category"]=cat
        if cur: p["cursor"]=cur
        d=get(**p)
        if d is None: print("FAILED page",job,len(rows),flush=True); break
        rows+=d.get("data",[]); pg=d.get("pagination",{}); cur=pg.get("next_cursor")
        if not pg.get("has_more") or not cur: break
    return job,rows[:5000]
jobs=[(tp,c) for tp in ["all","month"] for c in CATS]+[("week",None)]
users={}
with ThreadPool(6) as p:
    for job,rows in p.imap_unordered(scan,jobs):
        print("rows",job[0],job[1] or "overall",len(rows),flush=True)
        for x in rows:
            u=x["user_id"].split("-")[0].lower()
            e=users.setdefault(u,{"name":x.get("user_name"),"lists":{}})
            e["lists"][f"{job[0]}/{job[1] or 'overall'}"]=(float(x["pnl"]),float(x["volume"]),x.get("rank"))
print("unique users",len(users))
have={f[:-5].lower() for f in os.listdir(D) if f.endswith(".json")}
cands=[]
for u,e in users.items():
    best=None
    for k,(pnl,vol,rk) in e["lists"].items():
        if not k.startswith("all/") or vol<=0: continue
        roi=pnl/vol
        if pnl>=10000 and vol>=50000 and roi>=0.05 and (best is None or roi>best[1]): best=(k,roi,pnl,vol)
    if not best: continue
    mk=[k for k in e["lists"] if k.startswith("month/")]
    if not mk: continue
    mp=sum(e["lists"][k][0] for k in mk if k=="month/overall") if "month/overall" in e["lists"] else max(e["lists"][k][0] for k in mk)
    cands.append(dict(user=u,name=e["name"],best_list=best[0],pnl=best[2],volume=best[3],roi=best[1],month_pnl=mp,in_data=u in have))
cands.sort(key=lambda r:-r["roi"])
with open("scan_lb.csv","w",newline="") as f:
    w=csv.DictWriter(f,["user","name","best_list","pnl","volume","roi","month_pnl","in_data"]); w.writeheader(); w.writerows(cands)
new=[r for r in cands if not r["in_data"]]
dropped=[r for r in new if r["roi"]>3.0]
sel=[r for r in new if r["roi"]<=3.0][:120]
print("candidates",len(cands),"in_data",len(cands)-len(new),"new",len(new),"new roi>3 dropped",len(dropped),"selected",len(sel))
json.dump([r["user"] for r in sel],open("scan_sel.json","w"))
