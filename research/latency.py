"""Замер задержки Data API: lag = локальное время обнаружения - trade.timestamp."""
import json, time, os, urllib.request, urllib.error, statistics as st
BASE = os.path.expanduser("~/projects/polymarket-copy")
URL = "https://data-api.polymarket.com/v2/trades?limit=500"
DURATION, STEP = 20 * 60, 3
seen, lags, polls, errs = set(), [], 0, 0
t_end = time.time() + DURATION
first = True
while time.time() < t_end:
    t0 = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, headers={"User-Agent": "pm-analytics"}), timeout=15) as r:
            data = json.load(r).get("data", [])
        now = time.time(); polls += 1
        for t in data:
            k = (t["transaction_hash"], t["token_id"])
            if k in seen: continue
            seen.add(k)
            if not first: lags.append(now - t["timestamp"])  # первый опрос - только заполнение базы
        first = False
    except Exception:
        errs += 1
    time.sleep(max(0, STEP - (time.time() - t0)))

def q(p): return lags[min(len(lags) - 1, int(p * len(lags)))] if lags else float("nan")
lags.sort()
L = [f"polls={polls} errors={errs} new_trades={len(lags)} (poll every {STEP}s, limit=500, {DURATION//60} min)"]
if lags:
    L.append(f"lag seconds: p10={q(.1):.1f} p50={q(.5):.1f} p90={q(.9):.1f} max={lags[-1]:.1f} min={lags[0]:.1f} mean={st.mean(lags):.1f}")
    L.append("note: trade.timestamp has 1s resolution; negative/zero lag possible from clock skew")
    L.append("risk: if 500 trades/poll window is overrun by >500 trades per 3s, some trades are missed")
open(f"{BASE}/latency_out.txt", "w").write("\n".join(L))
print("\n".join(L))
