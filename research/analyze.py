import json, glob, os, math, statistics as st, collections, time, csv, sys

D = os.path.expanduser("~/projects/polymarket-copy/data")
NOW = time.time()
SPORTS = {"nfl", "nba", "mlb", "nhl", "epl", "cfb", "cbb", "ufc", "atp", "wta", "lal", "sea", "bun", "fl1",
          "ucl", "uel", "mls", "wnba", "cs2", "lol", "dota2", "val", "f1", "boxing", "ncaab", "ncaaf", "ipl", "cricket", "golf", "pga"}


def cat_of(p):
    s = (p.get("event_slug") or p.get("slug") or "").split("-")[0].lower()
    if s in SPORTS: return "sports"
    t = (p.get("title") or "").lower()
    if any(k in t for k in ["bitcoin", "ethereum", "solana", "xrp", "btc", "eth ", "crypto", "up or down"]): return "crypto"
    if any(k in t for k in ["election", "president", "trump", "senate", "governor", "mayor", "party", "prime minister", "vote", "fed ", "rate"]): return "politics/macro"
    if " vs" in t or "o/u" in t or "spread" in t: return "sports"
    return "other"


def finished_positions(r):
    seen = {}
    for p in r["closed"]:
        if p.get("total_size", 0) > 0:
            p["_cost"] = p["avg_price"] * p["total_size"]
            seen[p["token_id"]] = p
    for p in r["open"]:
        if p["token_id"] in seen: continue
        cp = p.get("current_price", 0.5)
        resolved = p.get("redeemable") or (round(cp, 3) in (0.0, 1.0) and (p.get("end_date") or "9") < time.strftime("%Y-%m-%d"))
        if resolved:
            p["_cost"] = p.get("total_cost_usdc") or p["avg_price"] * p["total_size"]
            seen[p["token_id"]] = p
    return [p for p in seen.values() if p["_cost"] > 1]  # отбрасываем пыль < $1


def stats(ps):
    if not ps: return None
    pnl = [p["total_pnl"] for p in ps]
    cost = [p["_cost"] for p in ps]
    rets = [p["total_pnl"] / p["_cost"] for p in ps]
    wins = [x for x in pnl if x > 0]
    losses = [x for x in pnl if x < 0]
    n = len(ps)
    sd = st.pstdev(rets) if n > 1 else 0
    return dict(
        n=n,
        winrate=len(wins) / n,
        winrate_usd=sum(c for c, x in zip(cost, pnl) if x > 0) / sum(cost),
        roi=sum(pnl) / sum(cost),
        pnl=sum(pnl),
        avg_entry=sum(p["avg_price"] * p["_cost"] for p in ps) / sum(cost),
        profit_factor=(sum(wins) / -sum(losses)) if losses else 99,
        tstat=(st.mean(pnl) / st.pstdev(pnl) * math.sqrt(n)) if n > 1 and st.pstdev(pnl) > 0 else 0,
        med_cost=st.median(cost),
        top1_share=max(pnl) / sum(wins) if wins else 1,
    )


rows = []
for fn in glob.glob(f"{D}/*.json"):
    r = json.load(open(fn))
    ps = finished_positions(r)
    if len(ps) < 20: continue
    a = stats(ps)
    rec = [p for p in ps if p.get("last_event_at", 0) > NOW - 90 * 86400]
    b = stats(rec) or {}
    # сделки: частота
    tr = r["trades"]
    tpd = 0
    if len(tr) >= 2:
        span = (max(t["timestamp"] for t in tr) - min(t["timestamp"] for t in tr)) / 86400
        tpd = len(tr) / max(span, 1 / 24)
    days_since_trade = (NOW - max(t["timestamp"] for t in tr)) / 86400 if tr else 999
    # обе стороны одного рынка (маркетмейкинг/хедж)
    by_cond = collections.defaultdict(set)
    for p in ps + r["open"]:
        by_cond[p["condition_id"]].add(p.get("outcome_index"))
    both = sum(1 for v in by_cond.values() if len(v) > 1) / max(len(by_cond), 1)
    cats = collections.Counter()
    for p in ps: cats[cat_of(p)] += p["_cost"]
    tc = sum(cats.values())
    allp = {p["token_id"]: p for p in r["open"] + r["closed"]}
    pos_pnl_sum = sum(p["total_pnl"] for p in allp.values())
    complete = len(r["closed"]) < 5000 and len(r["open"]) < 3000
    lb = {k: (r.get("lb_" + k) or {}) for k in ["day", "week", "month", "all"]}
    vol_all = lb["all"].get("volume") or 0
    span_days = (NOW - min(p.get("last_event_at", NOW) for p in ps)) / 86400
    rows.append(dict(
        user=r["user"], name=r["name"][:28],
        lb_pnl_all=lb["all"].get("pnl"), lb_vol_all=vol_all,
        lb_roi_all=(lb["all"].get("pnl") or 0) / vol_all if vol_all else None,
        lb_pnl_month=lb["month"].get("pnl"), lb_pnl_week=lb["week"].get("pnl"),
        n=a["n"], sample_days=round(span_days), truncated=len(r["closed"]) >= 5000,
        winrate=a["winrate"], winrate_usd=a["winrate_usd"], roi=a["roi"], avg_entry=a["avg_entry"],
        edge=a["winrate_usd"] - a["avg_entry"], profit_factor=a["profit_factor"], tstat=a["tstat"],
        top1_share=a["top1_share"], med_cost=a["med_cost"],
        n_90d=b.get("n", 0), winrate_90d=b.get("winrate"), roi_90d=b.get("roi"), pnl_90d=b.get("pnl"),
        fills_per_day=tpd, trades_per_day=len([p for p in ps+r["open"] if p.get("first_entry_at",0)>NOW-30*86400])/30, both_sides=both, days_since_trade=days_since_trade,
        main_cat=max(cats, key=cats.get), main_cat_share=cats[max(cats, key=cats.get)] / tc,
        pos_pnl_sum=pos_pnl_sum, complete=complete,
        consistent=(not complete) or abs(pos_pnl_sum - (lb["all"].get("pnl") or 0)) <= max(0.2 * abs(lb["all"].get("pnl") or 0), 3000),
        src=";".join(r["src"][:4]),
    ))

# фильтр «можно копировать»
def reasons(x):
    R = []
    if x["n"] < 50: R.append("мало сделок")
    if not x["consistent"]: R.append("PnL позиций не сходится с лидербордом")
    if x["roi"] < 0.05: R.append("ROI<5%")
    if x["tstat"] < 2: R.append("не значимо")
    if (x["lb_pnl_all"] or 0) <= 0: R.append("минус за всё время")
    if x["trades_per_day"] > 30: R.append("бот/частотник")
    if x["both_sides"] > 0.25: R.append("ставит на обе стороны")
    if x["top1_share"] > 0.35: R.append("прибыль от 1 ставки")
    if x["n_90d"] < 10: R.append("неактивен 90д")
    elif (x["roi_90d"] or 0) < 0: R.append("минус за 90д")
    if x["days_since_trade"] > 14: R.append("не торгует >14д")
    if x["med_cost"] < 10: R.append("микроставки")
    return R

for x in rows:
    x["fail"] = ", ".join(reasons(x))
    # итоговый скор: значимость × доходность, бонус за свежую форму
    x["score"] = x["tstat"] * min(x["roi"], 1) * (1 + max(min(x["roi_90d"] or 0, 1), -1))

rows.sort(key=lambda x: (x["fail"] != "", -x["score"]))
keys = list(rows[0].keys())
with open(os.path.expanduser("~/projects/polymarket-copy/traders.csv"), "w", newline="") as f:
    w = csv.DictWriter(f, keys); w.writeheader(); w.writerows(rows)

print("проанализировано:", len(rows), " прошли фильтр:", sum(1 for x in rows if not x["fail"]))
print("причины отсева:", collections.Counter(r for x in rows for r in x["fail"].split(", ") if r).most_common())
f = lambda v, p=0: "-" if v is None else (f"{v*100:.{p}f}%" if isinstance(v, float) and abs(v) < 50 else f"{v:,.0f}")
print(f"\n{'#':>2} {'ник':28} {'сделок':>6} {'винрейт':>7} {'вин$':>6} {'вход':>5} {'ROI':>6} {'ROI90':>6} {'PF':>5} {'t':>5} {'PnL всё':>11} {'в день':>6} {'медиан$':>8} категория")
for i, x in enumerate([x for x in rows if not x["fail"]][:int(sys.argv[1]) if len(sys.argv) > 1 else 30], 1):
    print(f"{i:>2} {x['name']:28} {x['n']:>6} {f(x['winrate']):>7} {f(x['winrate_usd']):>6} {x['avg_entry']:.2f} {f(x['roi']):>6} {f(x['roi_90d']):>6} {x['profit_factor']:>5.2f} {x['tstat']:>5.1f} {x['lb_pnl_all'] or 0:>11,.0f} {x['trades_per_day']:>6.1f} {x['med_cost']:>8,.0f} {x['main_cat']} {x['main_cat_share']*100:.0f}%")
