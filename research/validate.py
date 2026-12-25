"""Строгая симуляция копирования для 46 трейдеров shortlist.csv (equal stake $10)."""
import json, os, csv, time, math, random, statistics as st, collections, urllib.request, urllib.parse, urllib.error
import concurrent.futures as cf

BASE = os.path.expanduser("~/projects/polymarket-copy")
DATA, TEXT, PRICES, BOOKS = f"{BASE}/data", f"{BASE}/trades_ext", f"{BASE}/prices", f"{BASE}/books_summary.json"
for d in (TEXT, PRICES): os.makedirs(d, exist_ok=True)
NOW = time.time()
DAY = 86400
STAKE = 10.0
DELAYS = [0, 60, 300]
BD = int(os.environ.get("BD", "300"))
LIMIT = int(os.environ.get("LIMIT", "0"))
WORKERS = 8
MAXPOS = int(os.environ.get("MAXPOS", "0"))
TRADES_CAP = int(os.environ.get("TRADES_CAP", "15000"))
SPORT_KW = ["vs.", " vs ", "nba", "nfl", "nhl", "mlb", "epl", "ucl", "atp", "wta", "ufc", "win on 20", "o/u", "spread"]


def http(url, tries=7):
    """GET json; retry на 429/5xx/сетевые ошибки. None если 4xx (кроме 429) или исчерпаны попытки."""
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "pm-analytics"}), timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                ra = e.headers.get("Retry-After")
                time.sleep(float(ra) if ra and ra.replace(".", "").isdigit() else min(2 ** i, 30))
            else:
                return None
        except Exception:
            time.sleep(min(2 ** i, 30))
    return None


# ---------- 1. расширенные сделки ----------
def fetch_trades(u):
    fn = f"{TEXT}/{u}.json"
    if os.path.exists(fn): return json.load(open(fn))
    if TRADES_CAP != 15000: fn = f"{TEXT}/{u}.cap{TRADES_CAP}.json"  # не портим основной кэш
    if os.path.exists(fn): return json.load(open(fn))
    out, cur = [], None
    stop = NOW - 120 * DAY
    while len(out) < TRADES_CAP:
        q = dict(user=u, limit=1000)
        if cur: q["cursor"] = cur
        d = http("https://data-api.polymarket.com/v2/trades?" + urllib.parse.urlencode(q))
        if not d: break
        out += d.get("data", [])
        pg = d.get("pagination", {})
        cur = pg.get("next_cursor")
        if not pg.get("has_more") or not cur: break
        # NB: курсор передаём КАК ЕСТЬ: с добавленным "=" API отвечает 400 invalid cursor
        if out and min(t["timestamp"] for t in d["data"]) < stop: break
    out = out[:TRADES_CAP]
    json.dump(out, open(fn, "w"))
    return out


# ---------- 2. стаканы ----------
def book_summary(token):
    d = http("https://clob.polymarket.com/book?token_id=" + token)
    if not d: return None
    try:
        bids = [(float(x["price"]), float(x["size"])) for x in d.get("bids", [])]
        asks = [(float(x["price"]), float(x["size"])) for x in d.get("asks", [])]
    except Exception:
        return None
    if not bids or not asks: return None
    bb, ba = max(bids)[0], min(asks)[0]
    depth = sum(s * p for p, s in asks if p == ba)
    return dict(token=token, bid=bb, ask=ba, spread=ba - bb, ask_depth_usd=depth)


# ---------- позиции ----------
def load_positions(r):
    seen = {}
    for p in r["closed"]:
        p["_closed"] = True; seen[p["token_id"]] = p
    for p in r["open"]:
        if p["token_id"] not in seen:
            p["_closed"] = False; seen[p["token_id"]] = p
    out = []
    for p in seen.values():
        # total_cost_usdc у CLOSED часто 0/занижен -> max с avg_price*total_size (как analyze.py)
        c = max(p.get("total_cost_usdc") or 0, p.get("avg_price", 0) * p.get("total_size", 0))
        if c <= 1: continue
        p["_cost"] = c
        out.append(p)
    return out


# ---------- цены ----------
def history(token, t0):
    key = f"{PRICES}/{token[:40]}_{t0}"
    if os.path.exists(key + ".json"):
        h = json.load(open(key + ".json"))
        if h: return h
    if os.path.exists(key + ".empty"): return []
    url = "https://clob.polymarket.com/prices-history?" + urllib.parse.urlencode(
        dict(market=token, startTs=t0 - 120, endTs=t0 + 900, fidelity=1))
    d = http(url)
    if d is None: return []  # сбой: не кэшируем
    h = d.get("history", [])
    if h: json.dump(h, open(key + ".json", "w"))
    else: open(key + ".empty", "w").close()
    return h


def price_at(h, t):
    best = None
    for x in h:
        if x["t"] <= t: best = x["p"]
        else: break
    return best


def clip(x): return max(0.0, min(1.0, x))


def simulate_position(p, first_buy, sell_ts, hs, fee_rate):
    """Возвращает dict d->pnl или None (позиция пропускается для всех d)."""
    h0 = history(p["token_id"], first_buy)
    if not h0: return None
    P0 = price_at(h0, first_buy)
    if P0 is None: return None
    ps = {}
    for d in DELAYS:
        if d == 0: pe = p["avg_price"] + hs
        else:
            Pd = price_at(h0, first_buy + d)
            if Pd is None: return None
            pe = p["avg_price"] + (Pd - P0) + hs
        if pe >= 0.99 or pe <= 0.005: return None
        ps[d] = pe
    # выход
    ts_ = p.get("total_size") or 0
    ev = p["avg_price"] + p["total_pnl"] / ts_ if ts_ > 0 else p["avg_price"]
    still_open = (not p["_closed"]) and not p.get("redeemable") and p.get("status") != "REDEEMABLE"
    resolved = p.get("status") == "REDEEMABLE" or p.get("redeemable") or ev < 0.02 or ev > 0.98
    exits = {}
    if still_open:
        for d in DELAYS: exits[d] = clip(p.get("current_price", ev))
    elif resolved:
        for d in DELAYS: exits[d] = clip(ev)
    else:
        hsell = history(p["token_id"], sell_ts) if sell_ts else []
        Ps = price_at(hsell, sell_ts) if hsell else None
        for d in DELAYS:
            drift = 0.0
            if Ps is not None and d:
                Pd = price_at(hsell, sell_ts + d)
                if Pd is not None: drift = Pd - Ps
            exits[d] = clip(ev + drift - hs)
    # fee model fitted on data: taker fee ~= 0.04*shares*p*(1-p), since 2026-05-01; also on sells
    FEE_ON = first_buy >= 1777593600
    sold = not still_open and not resolved
    out = {}
    for d in DELAYS:
        sh = STAKE / ps[d]
        fee = sh * 0.04 * ps[d] * (1 - ps[d]) if FEE_ON else 0.0
        if FEE_ON and sold: fee += sh * 0.04 * exits[d] * (1 - exits[d])
        out[d] = sh * (exits[d] - ps[d]) - fee
    return out


def cluster_roi(items, key_pnl):
    """items: list of (event, pnl) ."""
    return sum(x[1] for x in items) / (STAKE * len(items)) if items else None


def bootstrap(items, n=2000):
    cl = collections.defaultdict(lambda: [0.0, 0])
    for ev, pnl in items:
        cl[ev][0] += pnl; cl[ev][1] += 1
    cl = list(cl.values())
    if len(cl) < 2: return None, None, None
    rnd = random.Random(1)
    vals = []
    for _ in range(n):
        s = c = 0
        for a, b in rnd.choices(cl, k=len(cl)):
            s += a; c += b
        vals.append(s / (STAKE * c))
    vals.sort()
    return vals[int(.05 * n)], vals[int(.25 * n)], vals[n // 2]


def analyze_trader(row):
    u = row["user"]
    r = json.load(open(f"{DATA}/{u}.json"))
    trades = fetch_trades(u)
    ps = load_positions(r)
    all_pos_for_fee = r["closed"] + r["open"]
    ec = sum(p.get("entry_cost_usdc") or 0 for p in all_pos_for_fee)
    fee_rate = 0.0  # replaced by price-based model in simulate_position
    fee_share = sum(1 for p in all_pos_for_fee if (p.get("entry_fees_usdc") or 0) > 0) / max(len(all_pos_for_fee), 1)
    # спред
    cand = [p for p in r["open"] if not p.get("redeemable") and 0.03 < p.get("current_price", 0) < 0.97]
    cand.sort(key=lambda p: -(p.get("current_value") or 0))
    books = [b for b in (book_summary(p["token_id"]) for p in cand[:25]) if b]
    hs = st.median(b["spread"] for b in books) / 2 if books else 0.01
    # ленты сделок
    by_tok = collections.defaultdict(list)
    for t in trades: by_tok[t["token_id"]].append(t)
    for v in by_tok.values(): v.sort(key=lambda t: t["timestamp"])
    elig = [p for p in ps if p.get("first_entry_at", 0) >= NOW - 90 * DAY]
    if MAXPOS: elig = sorted(elig, key=lambda p: -p.get("first_entry_at", 0))[:MAXPOS]
    jobs = []
    for p in elig:
        tl = by_tok.get(p["token_id"], [])
        buys = [t for t in tl if t["side"] == "BUY"]
        if not buys: continue
        fb = buys[0]["timestamp"]
        bought = sold = 0.0; sell_ts = None
        tb = sum(t["size"] for t in buys)
        for t in tl:
            if t["side"] == "BUY": bought += t["size"]
            else:
                sold += t["size"]
                if sell_ts is None and tb > 0 and sold >= 0.5 * tb: sell_ts = t["timestamp"]
        jobs.append((p, fb, sell_ts))
    sims = []
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        futs = [ex.submit(simulate_position, p, fb, sts, hs, fee_rate) for p, fb, sts in jobs]
        for (p, fb, sts), f in zip(jobs, futs):
            res = f.result()
            if res: sims.append((p, res))
    n = len(sims)
    out = dict(user=u, name=row["name"], old_verdict=row["verdict"], eligible=len(elig), sim_n=n,
               coverage=n / len(elig) if elig else 0, half_spread=hs, n_books=len(books),
               med_ask_depth_usd=st.median(b["ask_depth_usd"] for b in books) if books else None,
               fee_rate=fee_rate, fee_share=fee_share)
    for d in DELAYS:
        out[f"roi_eq_{d}"] = sum(s[1][d] for s in sims) / (STAKE * n) if n else None
    l30 = [s for s in sims if s[0]["first_entry_at"] >= NOW - 30 * DAY]
    out["last30_n"] = len(l30)
    out["last30_roi"] = sum(s[1][BD] for s in l30) / (STAKE * len(l30)) if l30 else None
    items = [(s[0].get("event_slug") or s[0]["condition_id"], s[1][BD]) for s in sims]
    out["boot_p05"], out["boot_p25"], out["boot_med"] = bootstrap(items) if n else (None, None, None)
    ev = collections.defaultdict(float)
    cnt = collections.Counter()
    for e, v in items: ev[e] += v; cnt[e] += 1
    pos = sum(v for v in ev.values() if v > 0)
    out["top_event_share"] = max(ev.values()) / pos if pos > 0 else None
    top3 = set(sorted(ev, key=lambda e: -ev[e])[:3])
    rest_n = sum(c for e, c in cnt.items() if e not in top3)
    out["roi_ex_top3"] = sum(v for e, v in ev.items() if e not in top3) / (STAKE * rest_n) if rest_n else None
    holds = [(s[0]["last_event_at"] - s[0]["first_entry_at"]) / 3600 for s in sims if s[0].get("last_event_at") and s[0].get("first_entry_at")]
    out["hold_h"] = st.median(holds) if holds else None
    def is_sport(p):
        s = " ".join(str(p.get(k) or "") for k in ("title", "slug", "event_slug")).lower()
        return any(k in s for k in SPORT_KW)
    out["sports_share"] = sum(1 for s in sims if is_sport(s[0])) / n if n else None
    # MTM: все позиции 90д включая открытые (total_pnl у открытых = realized+unrealized), в долларах трейдера
    q = [p for p in ps if p.get("first_entry_at", 0) >= NOW - 90 * DAY]
    out["mtm_roi"] = sum(p["total_pnl"] for p in q) / sum(p["_cost"] for p in q) if q else None
    out["books"] = books
    out["cond_ids"] = sorted({p["condition_id"] for p in q})
    return out


def pct(v): return "-" if v is None else f"{v*100:+.1f}%"


def main():
    rows = list(csv.DictReader(open(f"{BASE}/shortlist.csv")))
    if LIMIT: rows = rows[:LIMIT]
    results = []
    books_all = {}
    for i, row in enumerate(rows):
        t0 = time.time()
        try:
            res = analyze_trader(row)
        except Exception as e:
            import traceback; traceback.print_exc()
            continue
        results.append(res)
        print(f"[{i+1}/{len(rows)}] {row['name']} sim_n={res['sim_n']}/{res['eligible']} roi300={pct(res['roi_eq_300'])} {time.time()-t0:.0f}s", flush=True)
    for x in results:
        r5, p05, p25 = x[f"roi_eq_{BD}"], x["boot_p05"], x["boot_p25"]
        if (r5 is not None and r5 >= 0.03 and p05 is not None and p05 > 0 and x["roi_ex_top3"] is not None and x["roi_ex_top3"] > 0
                and x["coverage"] >= 0.6 and x["sim_n"] >= 30): v = "копировать"
        elif r5 is not None and r5 > 0 and p25 is not None and p25 > 0: v = "наблюдать"
        else: v = "нет"
        x["new_verdict"] = v
    order = {"копировать": 0, "наблюдать": 1, "нет": 2}
    results.sort(key=lambda x: (order[x["new_verdict"]], -(x["roi_eq_300"] if x["roi_eq_300"] is not None else -9)))
    json.dump({x["user"]: dict(name=x["name"], half_spread=x["half_spread"], books=x["books"]) for x in results}, open(BOOKS, "w"))
    # CSV
    cols = [k for k in results[0].keys() if k not in ("cond_ids", "books")]
    with open(f"{BASE}/validated.csv", "w", newline="") as f:
        w = csv.DictWriter(f, cols, extrasaction="ignore"); w.writeheader(); w.writerows(results)
    # отчёт
    L = [f"{'name':24} {'sim_n':>5} {'cov':>4} {'hspr':>5} {'fee':>5} {'roi0':>7} {'roi60':>7} {'roi300':>7} {'p05':>7} {'p25':>7} {'exTop3':>7} {'topEv':>5} {'l30':>7} {'mtm':>7} {'sport':>5} {'hold_h':>6} {'old':11} new"]
    for x in results:
        L.append(f"{x['name'][:24]:24} {x['sim_n']:>5} {x['coverage']*100:>3.0f}% {x['half_spread']:.3f} {x['fee_rate']*100:>4.1f}% "
                 f"{pct(x['roi_eq_0']):>7} {pct(x['roi_eq_60']):>7} {pct(x['roi_eq_300']):>7} {pct(x['boot_p05']):>7} {pct(x['boot_p25']):>7} "
                 f"{pct(x['roi_ex_top3']):>7} {(x['top_event_share'] or 0)*100:>4.0f}% {pct(x['last30_roi']):>7} {pct(x['mtm_roi']):>7} "
                 f"{(x['sports_share'] or 0)*100:>4.0f}% {x['hold_h'] or 0:>6.1f} {x['old_verdict']:11} {x['new_verdict']}")
    L.append("")
    L.append("Overlap (Jaccard condition_id, 90d) among old 'копировать' traders, pairs > 0.1:")
    cp = [x for x in results if x["old_verdict"] == "копировать"]
    found = 0
    for i in range(len(cp)):
        for j in range(i + 1, len(cp)):
            a, b = set(cp[i]["cond_ids"]), set(cp[j]["cond_ids"])
            jac = len(a & b) / len(a | b) if a | b else 0
            if jac > 0.1:
                found += 1; L.append(f"  {cp[i]['name'][:24]:24} x {cp[j]['name'][:24]:24} J={jac:.3f} (common={len(a&b)})")
    if not found: L.append("  none")
    open(f"{BASE}/validate_out.txt", "w").write("\n".join(L))
    print("\n".join(L))


if __name__ == "__main__":
    main()
