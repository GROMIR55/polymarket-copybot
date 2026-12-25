"""Второй этап: для шортлиста симулируем копирование с задержкой и считаем стабильность."""
import json, glob, os, csv, time, statistics as st, collections, urllib.request, urllib.parse, concurrent.futures as cf, sys

exec(open(os.path.expanduser("~/projects/polymarket-copy/analyze.py")).read().split("rows = []")[0])
BASE = os.path.expanduser("~/projects/polymarket-copy")
CACHE = f"{BASE}/prices"; os.makedirs(CACHE, exist_ok=True)
DELAYS = [60, 300]  # секунды
MAX_POS = 120       # позиций на трейдера для симуляции


def history(token, t0):
    fn = f"{CACHE}/{token[:40]}_{t0}.json"
    if os.path.exists(fn): return json.load(open(fn))
    url = "https://clob.polymarket.com/prices-history?" + urllib.parse.urlencode(
        dict(market=token, startTs=t0 - 120, endTs=t0 + 900, fidelity=1))
    h = []
    for i in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "pm-analytics"}), timeout=20) as r:
                h = json.load(r).get("history", []); break
        except Exception:
            time.sleep(2 * (i + 1))
    json.dump(h, open(fn, "w"))
    return h


def price_at(h, t):
    best = None
    for x in h:
        if x["t"] <= t: best = x["p"]
        else: break
    return best


def deep(row):
    r = json.load(open(f"{D}/{row['user']}.json"))
    ps = finished_positions(r)
    # помесячно / просадка
    ps_sorted = sorted(ps, key=lambda p: p.get("last_event_at", 0))
    months = collections.defaultdict(float)
    cum = peak = mdd = 0
    for p in ps_sorted:
        months[time.strftime("%Y-%m", time.gmtime(p.get("last_event_at", 0)))] += p["total_pnl"]
        cum += p["total_pnl"]; peak = max(peak, cum); mdd = max(mdd, peak - cum)
    holds = [(p["last_event_at"] - p["first_entry_at"]) / 3600 for p in ps if p.get("first_entry_at") and p.get("last_event_at")]
    # первые покупки по токену из ленты исполнений
    first = {}
    for t in sorted(r["trades"], key=lambda t: t["timestamp"]):
        if t["side"] == "BUY" and t["token_id"] not in first: first[t["token_id"]] = t
    sells = sum(1 for t in r["trades"] if t["side"] == "SELL") / max(len(r["trades"]), 1)
    sim = {d: [0.0, 0.0, 0.0] for d in [0] + DELAYS}  # cost, pnl, n
    used = 0
    for p in sorted(ps, key=lambda p: -p.get("last_event_at", 0)):
        t = first.get(p["token_id"])
        if not t or used >= MAX_POS: continue
        h = history(p["token_id"], t["timestamp"])
        if not h: continue
        used += 1
        exit_ps = p["avg_price"] + p["total_pnl"] / p["total_size"]  # выручка на акцию у трейдера
        base = price_at(h, t["timestamp"]) or t["price"]
        for d in [0] + DELAYS:
            pd = price_at(h, t["timestamp"] + d) if d else t["price"]
            if pd is None or pd <= 0 or pd >= 0.995: continue
            # дрейф цены после его входа переносим на его среднюю цену
            entry = min(0.99, p["avg_price"] + (pd - (base if d else t["price"])))
            sh = p["_cost"] / p["avg_price"]  # копируем тот же объём в долларах
            c = entry * sh
            sim[d][0] += c; sim[d][1] += (exit_ps - entry) * sh; sim[d][2] += 1
    out = dict(
        months=len(months), pos_months=sum(1 for v in months.values() if v > 0) / max(len(months), 1),
        max_dd=mdd, dd_to_pnl=mdd / max(cum, 1), hold_h_med=st.median(holds) if holds else None,
        sell_share=sells, sim_n=used,
    )
    for d in [0] + DELAYS:
        out[f"copy_roi_{d}s"] = sim[d][1] / sim[d][0] if sim[d][0] else None
    c0 = out["copy_roi_0s"]
    for d in DELAYS:
        cd = out[f"copy_roi_{d}s"]
        out[f"slip_{d}s"] = (c0 - cd) if c0 is not None and cd is not None else None
        base_roi = float(row["roi_90d"]) if row["roi_90d"] not in ("", None) else float(row["roi"])
        out[f"est_copy_{d}s"] = base_roi - out[f"slip_{d}s"] if out[f"slip_{d}s"] is not None else None
    tot = sum(p["_cost"] for p in ps_sorted[-300:])
    out["sim_coverage"] = sum(p["_cost"] for p in ps_sorted[-300:] if p["token_id"] in first) / tot if tot else 0
    out["month_pnl"] = " ".join(f"{k[2:]}:{v/1000:+.0f}k" for k, v in sorted(months.items())[-8:])
    return {**row, **out}


if __name__ == "__main__":
    rows = list(csv.DictReader(open(f"{BASE}/traders.csv")))
    soft = {"не значимо", "мало сделок", ""}
    short = [x for x in rows if set(x["fail"].split(", ")) <= soft and float(x["tstat"]) >= 1.5 and int(x["n"]) >= 30]
    print("шортлист:", len(short), flush=True)
    with cf.ThreadPoolExecutor(8) as ex:
        res = list(ex.map(deep, short))
    for x in res:
        c5 = x["est_copy_300s"]
        x["verdict"] = ("копировать" if not x["fail"] and c5 and c5 > 0.05 and x["pos_months"] >= 0.6 and x["sim_coverage"] >= 0.5
                        else "наблюдать" if c5 and c5 > 0 else "нет")
    res.sort(key=lambda x: ({"копировать": 0, "наблюдать": 1, "нет": 2}[x["verdict"]], -(x["est_copy_300s"] or -9)))
    with open(f"{BASE}/shortlist.csv", "w", newline="") as f:
        w = csv.DictWriter(f, list(res[0].keys())); w.writeheader(); w.writerows(res)
    P = lambda v: "-" if v in (None, "") else f"{float(v)*100:+.0f}%"
    print(f"{'вердикт':11} {'ник':24} {'n':>5} {'вин':>4} {'вход':>5} {'ROI':>5} {'90д':>5} {'потеря1м':>8} {'потеря5м':>8} {'итог5м':>6} {'покр':>4} {'мес+':>5} {'держит,ч':>8} {'PnL всё':>10} кат")
    for x in res:
        print(f"{x['verdict']:11} {x['name'][:24]:24} {x['n']:>5} {float(x['winrate'])*100:>3.0f}% {float(x['avg_entry']):.2f} {P(x['roi']):>5} {P(x['roi_90d']):>5} "
              f"{P(x['slip_60s']):>8} {P(x['slip_300s']):>8} {P(x['est_copy_300s']):>6} {x['sim_coverage']*100:>3.0f}% {x['pos_months']*100:>4.0f}% {x['hold_h_med'] or 0:>8.0f} {float(x['lb_pnl_all'] or 0):>10,.0f} {x['main_cat']}")
