"""Проверка одного кошелька: python3 check_one.py <addr> <name>  (BD=60 по умолчанию)"""
import os, sys, json
os.environ.setdefault("BD", "60")
u, name = sys.argv[1].lower(), sys.argv[2]
src = open("collect.py").read().split("# 1. candidates")[0]
exec(src)
fn = f"{OUT}/{u}.json"
if not os.path.exists(fn):
    r = {"user": u, "name": name, "src": ["manual"]}
    for tp in ["day","week","month","all"]:
        r["lb_"+tp] = get("leaderboard", time_period=tp, user=u).get("data")
    r["closed"] = paged("positions",5000,user=u,status="CLOSED",sort_by="TIMESTAMP")
    r["open"] = paged("positions",3000,user=u,status="OPEN",sort_by="TIMESTAMP")
    r["trades"] = paged("trades",1000,user=u)
    json.dump(r, open(fn,"w"))
r = json.load(open(fn))
print("closed",len(r["closed"]),"open",len(r["open"]),"trades",len(r["trades"]))
for k in ["day","week","month","all"]:
    x = r.get("lb_"+k) or {}
    print("LB",k,"pnl",x.get("pnl"),"vol",x.get("volume"),"rank",x.get("rank_pnl"))
# базовые метрики analyze.py
A = open("analyze.py").read().split("rows = []")[0]
exec(A)
ps = finished_positions(r); a = stats(ps)
NOWt = NOW
rec = [p for p in ps if p.get("last_event_at",0) > NOWt-90*86400]; b = stats(rec) or {}
print("ALL", {k: (round(v,3) if isinstance(v,float) else v) for k,v in a.items()})
print("90D", {k: (round(v,3) if isinstance(v,float) else v) for k,v in b.items()})
allp = {p["token_id"]: p for p in r["open"]+r["closed"]}
print("pos_pnl_sum", round(sum(p["total_pnl"] for p in allp.values())))
import collections
bc = collections.defaultdict(set)
for p in ps+r["open"]: bc[p["condition_id"]].add(p.get("outcome_index"))
print("both_sides", round(sum(len(v)>1 for v in bc.values())/max(len(bc),1),3))
print("trades/day 30d", len([p for p in ps+r["open"] if p.get("first_entry_at",0)>NOWt-30*86400])/30)
months = collections.defaultdict(float)
import datetime
for p in ps: months[datetime.datetime.utcfromtimestamp(p["last_event_at"]).strftime("%Y-%m")] += p["total_pnl"]
print("months", {m: round(v) for m,v in sorted(months.items())[-12:]})
print("open unrealized", round(sum(p.get("total_pnl",0) for p in r["open"] if not p.get("redeemable"))), "open value", round(sum(p.get("current_value",0) or 0 for p in r["open"])))
top = sorted(ps, key=lambda p: -p["total_pnl"])[:5]
for p in top: print("TOP", round(p["total_pnl"]), round(p["_cost"]), p["title"][:70])
cats = collections.Counter(p["title"][:40] for p in rec)
# строгая симуляция
import validate as V
res = V.analyze_trader({"user": u, "name": name, "verdict": "-"})
for k,v in res.items():
    if not isinstance(v,(list,dict)): print("SIM",k, round(v,4) if isinstance(v,float) else v)
