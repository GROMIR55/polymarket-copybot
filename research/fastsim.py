import os
os.environ["BD"] = "60"; os.environ.setdefault("MAXPOS", "150"); os.environ.setdefault("TRADES_CAP", "5000")
import csv, time, json
from multiprocessing.pool import ThreadPool
import validate as V
rows = [r for r in csv.DictReader(open("rank.csv")) if r["pass"] == "True"][:int(os.environ.get("TOPN","30"))]
def run(r):
    t = time.time()
    try:
        x = V.analyze_trader(dict(user=r["user"], name=r["name"], verdict=""))
    except Exception as e:
        import traceback; traceback.print_exc(); return None
    x.update(main_cat=r["main_cat"], specialist=r["specialist"], activity=float(r["activity"]))
    print(f"{r['name']} sim_n={x['sim_n']}/{x['eligible']} {time.time()-t:.0f}s", flush=True)
    return x
with ThreadPool(4) as p: res = [x for x in p.map(run, rows, chunksize=1) if x]
for x in res:
    r6, p05, p25 = x["roi_eq_60"], x["boot_p05"], x["boot_p25"]
    if r6 is not None and r6 >= 0.03 and p05 is not None and p05 > 0 and x["roi_ex_top3"] is not None and x["roi_ex_top3"] > 0 and x["coverage"] >= 0.5 and x["sim_n"] >= 30: v = "копировать"
    elif r6 is not None and r6 > 0 and p25 is not None and p25 > 0: v = "наблюдать"
    else: v = "нет"
    x["verdict"] = v
order = {"копировать": 0, "наблюдать": 1, "нет": 2}
res.sort(key=lambda x: (order[x["verdict"]], -(x["roi_eq_60"] if x["roi_eq_60"] is not None else -9)))
cols = ["name", "user", "main_cat", "specialist", "activity", "eligible", "sim_n", "coverage", "roi_eq_0", "roi_eq_60", "roi_eq_300", "boot_p05", "boot_p25", "roi_ex_top3", "last30_n", "last30_roi", "sports_share", "hold_h", "half_spread", "mtm_roi", "verdict"]
with open("fastsim.csv", "w", newline="") as f:
    w = csv.DictWriter(f, cols, extrasaction="ignore"); w.writeheader(); w.writerows(res)
pc = lambda v: "    -" if v is None else f"{v*100:+6.1f}%"
L = [f"{'name':28} {'address':42} {'cat':14} sp {'act':>5} {'sim_n':>5} {'cov':>4} {'r0':>7} {'r60':>7} {'r300':>7} {'p05':>7} {'p25':>7} {'ex3':>7} {'l30':>7} {'sport':>5} {'hold_h':>7} verdict"]
for x in res:
    L.append(f"{x['name'][:28]:28} {x['user']:42} {x['main_cat']:14} {'Y' if x['specialist'] in (True,'True') else '-':>2} {x['activity']:>5.1f} {x['sim_n']:>5} {x['coverage']*100:>3.0f}% {pc(x['roi_eq_0'])} {pc(x['roi_eq_60'])} {pc(x['roi_eq_300'])} {pc(x['boot_p05'])} {pc(x['boot_p25'])} {pc(x['roi_ex_top3'])} {pc(x['last30_roi'])} {(x['sports_share'] or 0)*100:>4.0f}% {x['hold_h'] or 0:>7.1f} {x['verdict']}")
open("fastsim_out.txt", "w").write("\n".join(L)); print("\n".join(L))
