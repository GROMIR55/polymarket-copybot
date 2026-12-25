"""Walk-forward: отбор по train до cutoff, оценка на позициях после cutoff."""
import json, glob, os, math, csv, statistics as st, collections, calendar, time
BASE = os.path.expanduser("~/projects/polymarket-copy")
CUTS = [("2026-09-01", calendar.timegm((2026, 9, 1, 0, 0, 0))), ("2026-10-01", calendar.timegm((2026, 10, 1, 0, 0, 0)))]
DAY = 86400
copy_names = {x["user"]: x["name"] for x in csv.DictReader(open(f"{BASE}/shortlist.csv")) if x["verdict"] == "копировать"}


def load_positions(r):
    seen = {}
    for p in r["closed"]:
        p["_closed"] = True; seen[p["token_id"]] = p
    for p in r["open"]:
        if p["token_id"] not in seen:
            p["_closed"] = False; seen[p["token_id"]] = p
    out = []
    for p in seen.values():
        # total_cost_usdc у CLOSED часто 0/мусор (занижено) -> берём max с avg_price*total_size (как analyze.py)
        c = max(p.get("total_cost_usdc") or 0, p.get("avg_price", 0) * p.get("total_size", 0))
        if c <= 1: continue
        p["_cost"] = c
        cp = p.get("current_price", 0.5)
        p["_res"] = bool(p["_closed"] or p.get("redeemable") or round(cp, 3) in (0.0, 1.0))
        out.append(p)
    return out


def tstat(pnl):
    n = len(pnl)
    if n < 2: return 0
    sd = st.pstdev(pnl)
    return st.mean(pnl) / sd * math.sqrt(n) if sd > 0 else 0


def train_feats(r, ps, C):
    tr = [p for p in ps if p.get("first_entry_at", 0) < C and p["_res"] and p.get("last_event_at", 0) < C]
    if not tr: return None
    pnl = [p["total_pnl"] for p in tr]
    cost = sum(p["_cost"] for p in tr)
    by_c = collections.defaultdict(set)
    for p in tr: by_c[p["condition_id"]].add(p.get("outcome_index"))
    both = sum(1 for v in by_c.values() if len(v) > 1) / len(by_c)
    ev = collections.defaultdict(float)
    for p in tr: ev[p.get("event_slug") or p["condition_id"]] += p["total_pnl"]
    pos = sum(v for v in ev.values() if v > 0)
    top = max(ev.values()) / pos if pos > 0 else 1
    w = C - 30 * DAY
    tpd = sum(1 for p in ps if w <= p.get("first_entry_at", 0) < C) / 30
    active = tpd > 0 or any(w <= t["timestamp"] < C for t in r["trades"])
    months = {time.strftime("%Y-%m", time.gmtime(p.get("last_event_at", 0))) for p in tr}
    return dict(n=len(tr), roi=sum(pnl) / cost, tstat=tstat(pnl), both=both, tpd=tpd, top=top, active=active, n_months=len(months))


def selected(f):
    return f["n"] >= 30 and f["roi"] >= 0.05 and f["tstat"] >= 2 and f["both"] < 0.25 and f["tpd"] <= 30 and f["top"] <= 0.35 and f["active"]


def test_feats(ps, C):
    te = [p for p in ps if p.get("first_entry_at", 0) >= C]
    if not te: return None
    rets, pn, cs = [], 0, 0
    for p in te:
        pnl = p["total_pnl"] if p["_res"] else p.get("current_value", 0) - p["_cost"]
        rets.append(pnl / p["_cost"]); pn += pnl; cs += p["_cost"]
    return dict(n=len(te), eq=st.mean(rets), usd=pn / cs, pnl=pn, cost=cs)


res = {c[0]: [] for c in CUTS}
for fn in glob.glob(f"{BASE}/data/*.json"):
    r = json.load(open(fn))
    ps = load_positions(r)
    for lab, C in CUTS:
        f = train_feats(r, ps, C)
        t = test_feats(ps, C)
        if f is None: continue
        res[lab].append(dict(user=r["user"], name=r["name"], f=f, sel=selected(f), t=t))
    del r, ps

out = []
def P(x): return "-" if x is None else f"{x*100:+.1f}%"
def grp(rows, label):
    rr = [x for x in rows if x["t"] and x["t"]["n"] >= 10]
    if not rr: out.append(f"  {label:13} traders(n_test>=10)=0"); return
    eq = [x["t"]["eq"] for x in rr]
    pc = sum(x["t"]["pnl"] for x in rr) / sum(x["t"]["cost"] for x in rr)
    out.append(f"  {label:13} traders={len(rr):4}  eq median={P(st.median(eq))} mean={P(st.mean(eq))}  usd-pooled={P(pc)}  share eq>0={sum(1 for e in eq if e > 0)/len(rr)*100:.0f}%")

for lab, C in CUTS:
    rows = res[lab]
    sel = [x for x in rows if x["sel"]]
    out.append(f"=== cutoff {lab}: traders with train data={len(rows)}, selected={len(sel)} ===")
    grp(sel, "SELECTED"); grp([x for x in rows if not x["sel"]], "NOT selected"); grp(rows, "ALL")
    out.append("  Selected (sorted by test_roi_equal; n_test>=1):")
    out.append(f"  {'name':26} {'addr':44} {'train_roi':>9} {'train_n':>7} {'test_roi_eq':>11} {'test_roi_usd':>12} {'n_test':>6}")
    for x in sorted(sel, key=lambda x: -(x["t"]["eq"] if x["t"] else -9)):
        t = x["t"]
        out.append(f"  {x['name'][:26]:26} {x['user']:44} {P(x['f']['roi']):>9} {x['f']['n']:>7} {P(t and t['eq']):>11} {P(t and t['usd']):>12} {t['n'] if t else 0:>6}")
    out.append(f"  17 'копировать' from shortlist at {lab}:")
    byu = {x["user"]: x for x in rows}
    for u, nm in copy_names.items():
        x = byu.get(u)
        if not x: out.append(f"    {nm[:24]:24} no train data"); continue
        t = x["t"]; f = x["f"]
        why = "" if x["sel"] else " fail:" + ",".join(k for k, ok in [("n", f["n"] >= 30), ("roi", f["roi"] >= .05), ("t", f["tstat"] >= 2), ("both", f["both"] < .25), ("tpd", f["tpd"] <= 30), ("top", f["top"] <= .35), ("active", f["active"])] if not ok)
        out.append(f"    {nm[:24]:24} selected={'YES' if x['sel'] else 'no '} train_roi={P(f['roi'])} n={f['n']} test_eq={P(t and t['eq'])} test_usd={P(t and t['usd'])} n_test={t['n'] if t else 0}{why}")
    out.append("")
open(f"{BASE}/wf_out.txt", "w").write("\n".join(out))
print("\n".join(out))
