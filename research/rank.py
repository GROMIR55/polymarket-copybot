import csv, collections, statistics as st, sys, json, glob, os, time, datetime
import random
mean = lambda x: sum(x) / len(x)
from multiprocessing import Pool
exec(open("analyze.py").read().split("rows = []")[0])
FEE_TS = 1777593600

def months3():
    d = datetime.datetime.utcfromtimestamp(NOW); y, m = d.year, d.month; out = []
    for _ in range(3):
        out.append((y, m)); m -= 1
        if m == 0: y, m = y - 1, 12
    return out
M3 = months3()

def boot(cl, rng, n=1000):
    # cl: list of (sum, count)
    if len(cl) < 2: return None, None
    v = []
    for _ in range(n):
        s = c = 0
        for a, b in rng.choices(cl, k=len(cl)): s += a; c += b
        v.append(s / c)
    v.sort()
    return v[int(.05 * n)], v[int(.10 * n)]

def clusters(items):  # items: (key, r)
    d = collections.defaultdict(lambda: [0.0, 0])
    for k, r in items: d[k][0] += r; d[k][1] += 1
    return d

def proc(fn):
    r = json.load(open(fn)); rng = random.Random(1)
    allp = finished_positions(r)
    ps = []
    for p in allp:
        ap = p.get("avg_price", 0)
        if p.get("last_event_at", 0) > NOW - 90 * 86400 and 0.03 <= ap <= 0.97:
            fee = 0.04 * (1 - ap) if p.get("first_entry_at", 0) >= FEE_TS else 0
            p["_r"] = min(p["total_pnl"] / p["_cost"] - fee, 5.0)
            ps.append(p)
    lb = (r.get("lb_all") or {}); lbp = lb.get("pnl") or 0
    by_cond = collections.defaultdict(set)
    for p in allp + r["open"]: by_cond[p["condition_id"]].add(p.get("outcome_index"))
    both = sum(1 for v in by_cond.values() if len(v) > 1) / max(len(by_cond), 1)
    pos_pnl_sum = sum(p["total_pnl"] for p in {p["token_id"]: p for p in r["open"] + r["closed"]}.values())
    complete = len(r["closed"]) < 5000 and len(r["open"]) < 3000
    consistent = (not complete) or abs(pos_pnl_sum - lbp) <= max(0.2 * abs(lbp), 3000)
    act = sum(1 for p in allp + r["open"] if p.get("first_entry_at", 0) > NOW - 30 * 86400) / 30
    o = dict(user=r["user"], name=r["name"][:28], n=len(ps), activity=act, both_sides=both, consistent=consistent, lb_pnl=lbp, pos_pnl_sum=pos_pnl_sum)
    if not ps:
        o.update(roi_eq=None, p05=None, p10=None, ex_top3=None, top_share=None, last30=None, pos_months=None, med_price=None, main_cat="-", main_share=0, specialist=False, cat_json="{}")
        return o
    rs = [p["_r"] for p in ps]
    cl = clusters([(p.get("event_slug") or p["condition_id"], p["_r"]) for p in ps])
    o["roi_eq"] = float(mean(rs))
    o["p05"], o["p10"] = boot(list(cl.values()), rng)
    srt = sorted(cl, key=lambda k: -cl[k][0])[:3]; rest = [(s, c) for k, (s, c) in cl.items() if k not in srt]
    o["ex_top3"] = sum(s for s, c in rest) / sum(c for s, c in rest) if rest else None
    pos = sum(s for s, c in cl.values() if s > 0)
    o["top_share"] = max(s for s, c in cl.values()) / pos if pos > 0 else 1.0
    l30 = [p["_r"] for p in ps if p["last_event_at"] > NOW - 30 * 86400]
    o["last30"] = float(mean(l30)) if l30 else None
    mm = collections.defaultdict(list)
    for p in ps:
        d = datetime.datetime.utcfromtimestamp(p["last_event_at"]); mm[(d.year, d.month)].append(p["_r"])
    o["pos_months"] = sum(1 for m in M3 if mm.get(m) and mean(mm[m]) > 0) / 3
    o["med_price"] = st.median(p["avg_price"] for p in ps)
    cats = collections.defaultdict(list)
    for p in ps: cats[cat_of(p)].append(p)
    cj = {}
    for c, L in cats.items():
        ccl = clusters([(p.get("event_slug") or p["condition_id"], p["_r"]) for p in L])
        cj[c] = dict(n=len(L), share=len(L) / len(ps), roi=float(mean([p["_r"] for p in L])), p10=boot(list(ccl.values()), rng)[1])
    mc = max(cj, key=lambda c: cj[c]["share"])
    o["main_cat"], o["main_share"] = mc, cj[mc]["share"]
    o["specialist"] = cj[mc]["share"] >= 0.5 and (cj[mc]["p10"] or -1) > 0
    o["cat_json"] = json.dumps(cj)
    return o

def fails(o):
    R = []
    if o["n"] < 40: R.append("n<40")
    if not (0.3 <= o["activity"] <= 25): R.append("activity")
    if o["both_sides"] >= 0.25: R.append("both_sides")
    if not o["consistent"]: R.append("inconsistent")
    if o["roi_eq"] is None or o["roi_eq"] < 0.05: R.append("roi<5%")
    if o["p05"] is None or o["p05"] <= 0: R.append("p05<=0")
    if o["ex_top3"] is None or o["ex_top3"] <= 0: R.append("ex_top3<=0")
    if o["top_share"] is None or o["top_share"] > 0.35: R.append("top_cluster>0.35")
    return R

if __name__ == "__main__":
    t = time.time()
    with Pool(4) as pool: rows = pool.map(proc, sorted(glob.glob(f"{D}/*.json")), chunksize=8)
    for o in rows:
        R = fails(o); o["fail"] = ";".join(R); o["pass"] = not R
    rows.sort(key=lambda o: (not o["pass"], -(o["p10"] if o["p10"] is not None else -9)))
    with open("rank.csv", "w", newline="") as f:
        w = csv.DictWriter(f, list(rows[0].keys())); w.writeheader(); w.writerows(rows)
    P = [o for o in rows if o["pass"]]
    L = [f"traders: {len(rows)}, passing: {len(P)}, time {time.time()-t:.0f}s", "fail reasons (not exclusive):"]
    for k, v in collections.Counter(x for o in rows for x in o["fail"].split(";") if x).most_common(): L.append(f"  {k}: {v}")
    L.append(f"specialists among passing: {sum(o['specialist'] for o in P)}")
    L.append("")
    L.append(f"{'#':>2} {'name':28} {'addr':12} {'n':>4} {'act/d':>5} {'main_cat':15} {'sh':>4} spec {'roi':>6} {'p05':>6} {'p10':>6} {'ex3':>6} {'l30':>6} {'pm':>4} {'medP':>4}")
    pc = lambda v: "   -" if v is None else f"{v*100:5.1f}%"
    for i, o in enumerate(P[:40], 1):
        L.append(f"{i:>2} {o['name']:28} {o['user'][:6]}..{o['user'][-4:]} {o['n']:>4} {o['activity']:>5.1f} {o['main_cat']:15} {o['main_share']*100:3.0f}% {'Y' if o['specialist'] else '-':>4} {pc(o['roi_eq'])} {pc(o['p05'])} {pc(o['p10'])} {pc(o['ex_top3'])} {pc(o['last30'])} {o['pos_months']:.2f} {o['med_price']:.2f}")
    open("rank_out.txt", "w").write("\n".join(L)); print("\n".join(L))
