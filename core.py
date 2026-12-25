"""Ядро copybot: API, БД, логика копирования, статистика, Telegram."""
import re, json, os, sqlite3, sys, threading, time
from collections import OrderedDict
from datetime import datetime

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "copybot.db")
CFG_PATH = os.path.join(BASE, "config.json")
DATA_API = "https://data-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
HEADERS = {"User-Agent": "pm-copybot"}

_lock = threading.RLock()
_conn = None
_sess = requests.Session()
_sess.trust_env = False  # чтение данных напрямую; через HTTPS_PROXY идут только ордера (py-clob-client) и geoblock
_sess.headers.update(HEADERS)
MTM = {}          # token_id -> (best_bid, ts)
MTM_STATE = {"ts": 0}

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen_trades(tx_hash TEXT, token_id TEXT, trader TEXT, PRIMARY KEY(tx_hash, token_id, trader));
CREATE TABLE IF NOT EXISTS positions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, trader TEXT, "group" TEXT, token_id TEXT, condition_id TEXT,
  title TEXT, outcome TEXT, opened_at INTEGER, trader_ts INTEGER, detect_lag_s REAL, trader_price REAL,
  best_ask REAL, entry_price REAL, shares REAL, cost REAL, fee_in REAL, status TEXT,
  closed_at INTEGER, exit_price REAL, fee_out REAL, pnl REAL, close_reason TEXT);
CREATE INDEX IF NOT EXISTS ix_pos ON positions(trader, token_id, status);
CREATE TABLE IF NOT EXISTS events(ts INTEGER, level TEXT, msg TEXT);
CREATE TABLE IF NOT EXISTS skips(ts INTEGER, trader TEXT, title TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""


def load_config():
    with open(CFG_PATH, encoding="utf-8") as f:
        return json.load(f)


def db():
    global _conn
    with _lock:
        if _conn is None:
            _conn = sqlite3.connect(DB_PATH, check_same_thread=False)
            _conn.row_factory = sqlite3.Row
            _conn.executescript(SCHEMA)
            _conn.commit()
        return _conn


def q(sql, args=(), write=False):
    with _lock:
        c = db()
        cur = c.execute(sql, args)
        rows = cur.fetchall() if not write else None
        if write:
            c.commit()
            return cur
        return rows


def log(level, msg):
    msg = re.sub(r"bot\d+:[\w-]+", "bot***", str(msg))
    print(f"{datetime.now():%H:%M:%S} [{level}] {msg}", flush=True)
    try:
        q("INSERT INTO events(ts,level,msg) VALUES(?,?,?)", (int(time.time()), level, msg), write=True)
    except Exception as e:
        print("log db error", e, flush=True)


def get_setting(k):
    r = q("SELECT value FROM settings WHERE key=?", (k,))
    return r[0]["value"] if r else None


def set_setting(k, v):
    q("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k, str(v)), write=True)


# ---------------- HTTP ----------------
def get_json(url, params=None, retries=4):
    """JSON или None при 404. Бросает исключение после исчерпания ретраев."""
    delay = 1.0
    last = None
    for i in range(retries):
        try:
            r = _sess.get(url, params=params, timeout=15)
            if r.status_code == 404:
                return None
            if r.status_code == 429 or r.status_code >= 500:
                last = RuntimeError(f"HTTP {r.status_code} {url}")
            else:
                r.raise_for_status()
                return r.json()
        except (requests.RequestException, ValueError) as e:
            last = e
        if i < retries - 1:
            time.sleep(delay)
            delay *= 2
    raise last


def fetch_trades(addr, limit=50):
    j = get_json(f"{DATA_API}/v2/trades", {"user": addr, "limit": limit})
    return (j or {}).get("data", [])


def _levels(lst):
    out = []
    for l in lst or []:
        try:
            p, s = float(l["price"]), float(l["size"])
            if p > 0 and s > 0:
                out.append((p, s))
        except (KeyError, TypeError, ValueError):
            pass
    return out


def fetch_book(token_id):
    """(bids desc, asks asc); пустые списки если книги нет (404)."""
    j = get_json(f"{CLOB}/book", {"token_id": token_id})
    if not j:
        return [], []
    return (sorted(_levels(j.get("bids")), key=lambda x: -x[0]),
            sorted(_levels(j.get("asks")), key=lambda x: x[0]))


def fetch_market(cid):
    return get_json(f"{CLOB}/markets/{cid}")


# ---------------- fills ----------------
def fill_buy(asks, stake, fee_coef):
    """Идём по ask'ам, тратим до stake. -> dict или None если книга пуста."""
    if not asks:
        return None
    rem, shares, spent, fee = stake, 0.0, 0.0, 0.0
    for p, s in asks:
        if rem <= 1e-9:
            break
        take = min(rem, p * s)
        sh = take / p
        shares += sh
        spent += take
        fee += fee_coef * sh * p * (1 - p)
        rem -= take
    if shares <= 0:
        return None
    return {"shares": shares, "spent": spent, "avg": spent / shares, "fee": fee, "best_ask": asks[0][0]}


def fill_sell(bids, shares, fee_coef):
    """Продаём shares в bid'ы. Непроданный остаток считается обнулённым (консервативно)."""
    if not bids:
        return None
    left, sold, proceeds, fee = shares, 0.0, 0.0, 0.0
    for p, s in bids:
        if left <= 1e-9:
            break
        sh = min(left, s)
        sold += sh
        proceeds += sh * p
        fee += fee_coef * sh * p * (1 - p)
        left -= sh
    if sold <= 0:
        return None
    return {"sold": sold, "proceeds": proceeds, "avg": proceeds / sold, "fee": fee, "unsold": max(left, 0.0)}


# ---------------- Telegram ----------------
def _tg_token():
    return os.environ.get("TG_BOT_TOKEN")


def tg_chat_id():
    return os.environ.get("TG_CHAT_ID") or get_setting("tg_chat_id")


def tg_discover():
    tok = _tg_token()
    if not tok or tg_chat_id():
        return
    try:
        j = requests.get(f"https://api.telegram.org/bot{tok}/getUpdates", timeout=15).json()
        for u in j.get("result", []):
            ch = (u.get("message") or {}).get("chat") or {}
            if ch.get("type") == "private":
                set_setting("tg_chat_id", ch["id"])
                log("info", f"Telegram chat id найден: {ch['id']}")
                tg_send("✅ Copybot подключён. Режим: СИМУЛЯЦИЯ. Сюда будут приходить копи-сделки и ежедневный отчёт в 09:00 МСК.")
                return
    except Exception as e:
        log("warn", f"tg discover: {e}")


def tg_send(text):
    tok = _tg_token()
    if not tok:
        return
    def run():
        try:
            cid = tg_chat_id()
            if not cid:
                return
            requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                          json={"chat_id": cid, "text": text}, timeout=15)
        except Exception as e:
            log("warn", f"tg send: {e}")
    threading.Thread(target=run, daemon=True).start()


# ---------------- copy logic ----------------
def skip(trader, title, reason):
    q("INSERT INTO skips(ts,trader,title,reason) VALUES(?,?,?,?)",
      (int(time.time()), trader, title, reason), write=True)
    log("skip", f"{trader} «{title}»: {reason}")


def mark_seen(addr, tx, token):
    q("INSERT OR IGNORE INTO seen_trades(tx_hash,token_id,trader) VALUES(?,?,?)", (tx, token, addr), write=True)


def is_seen(addr, tx, token):
    return bool(q("SELECT 1 FROM seen_trades WHERE tx_hash=? AND token_id=? AND trader=?", (tx, token, addr)))


def _tx(t):
    return t.get("transaction_hash") or f"{t.get('timestamp')}-{t.get('size')}-{t.get('price')}"


def seed(cfg):
    for tr in cfg["traders"]:
        try:
            ts = fetch_trades(tr["addr"])
            for t in ts:
                mark_seen(tr["addr"], _tx(t), t["token_id"])
            log("info", f"seed {tr['name']}: {len(ts)} сделок помечено как виденные")
        except Exception as e:
            log("error", f"seed {tr['name']}: {e}")
        time.sleep(0.3)


def group_trades(trades):
    """Группируем филлы одной tx по (tx, token, side); старые первыми."""
    g = OrderedDict()
    for t in sorted(trades, key=lambda x: x.get("timestamp", 0)):
        k = (_tx(t), t["token_id"], t["side"])
        g.setdefault(k, []).append(t)
    out = []
    for (tx, token, side), fills in g.items():
        size = sum(float(f["size"]) for f in fills)
        price = sum(float(f["size"]) * float(f["price"]) for f in fills) / size if size else float(fills[0]["price"])
        f0 = fills[0]
        out.append({"tx": tx, "token": token, "side": side, "size": size, "price": price,
                    "ts": min(f["timestamp"] for f in fills), "cid": f0.get("condition_id"),
                    "title": f0.get("title", "?"), "outcome": f0.get("outcome", "?")})
    return out


def handle_buy(cfg, tr, d):
    name, title = tr["name"], d["title"]
    if q("SELECT 1 FROM positions WHERE trader=? AND token_id=? AND status='open'", (name, d["token"])):
        return True  # уже держим, без усреднения
    if not (cfg["min_price"] <= d["price"] <= cfg["max_price"]):
        skip(name, title, f"цена трейдера {d['price']:.3f} вне [{cfg['min_price']}, {cfg['max_price']}]")
        return True
    n_open = q("SELECT COUNT(*) c FROM positions WHERE status='open'")[0]["c"]
    if n_open >= cfg["max_open_positions"]:
        skip(name, title, "достигнут max_open_positions")
        return True
    bids, asks = fetch_book(d["token"])  # исключение -> повтор в след. цикле
    now = time.time()
    f = fill_buy(asks, cfg["stake_usd"], cfg["fee_coef"])
    if not f:
        skip(name, title, "пустой ask-стакан")
        return True
    if f["spent"] < 0.5 * cfg["stake_usd"]:
        skip(name, title, f"мало глубины: {f['spent']:.2f}$ из {cfg['stake_usd']}$")
        return True
    if not (cfg["min_price"] <= f["avg"] <= cfg["max_price"]):
        skip(name, title, f"цена входа {f['avg']:.3f} вне диапазона")
        return True
    if f["avg"] > f["best_ask"] + cfg["max_slippage"]:
        skip(name, title, f"проскальзывание: avg {f['avg']:.3f} > ask {f['best_ask']:.3f}+{cfg['max_slippage']}")
        return True
    if f["avg"] > d["price"] + cfg.get("max_slippage_vs_trader", 0.05):
        skip(name, title, f"avg {f['avg']:.3f} > цена трейдера {d['price']:.3f}+{cfg.get('max_slippage_vs_trader', 0.05)}")
        return True
    lag = now - d["ts"]
    q("""INSERT INTO positions(trader,"group",token_id,condition_id,title,outcome,opened_at,trader_ts,detect_lag_s,
         trader_price,best_ask,entry_price,shares,cost,fee_in,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'open')""",
      (name, tr["group"], d["token"], d["cid"], title, d["outcome"], int(now), d["ts"], lag, d["price"],
       f["best_ask"], f["avg"], f["shares"], f["spent"], f["fee"]), write=True)
    log("open", f"{name} купил {d['outcome']} «{title}» по {d['price']:.3f} -> мы {f['avg']:.3f}, ${f['spent']:.2f}, lag {lag:.0f}s")
    tg_send(f"🟢 Копия: {name} купил {d['outcome']} «{title}» по {d['price']:.2f} → мы {f['avg']:.2f}, ${f['spent']:.0f}")
    try:
        import live
        live.live_buy(cfg, tr, d, f, asks)
    except Exception as e:
        log("error", f"live hook buy: {e!r}")
    return True


def handle_sell(cfg, tr, d):
    name = tr["name"]
    try:
        import live
        live.live_sell(tr, d["token"])
    except Exception as e:
        log("error", f"live hook sell: {e!r}")
    rows = q("SELECT * FROM positions WHERE trader=? AND token_id=? AND status='open'", (name, d["token"]))
    if not rows:
        return True
    p = rows[0]
    bids, _ = fetch_book(d["token"])
    f = fill_sell(bids, p["shares"], cfg["fee_coef"])
    if not f:
        log("warn", f"{name}: пустой bid-стакан для закрытия «{p['title']}», повтор в след. цикле")
        return False
    pnl = f["proceeds"] - p["cost"] - p["fee_in"] - f["fee"]
    cur = q("""UPDATE positions SET status='closed',closed_at=?,exit_price=?,fee_out=?,pnl=?,close_reason='trader_sold'
               WHERE id=? AND status='open'""", (int(time.time()), f["avg"], f["fee"], pnl, p["id"]), write=True)
    if cur.rowcount:
        extra = f" (не продано {f['unsold']:.2f} акций, считаем 0)" if f["unsold"] > 1e-6 else ""
        log("close", f"{name} продал «{p['title']}»: выход {f['avg']:.3f}, PnL {pnl:+.2f}${extra}")
        tg_send(f"🔴 Закрыто: {name} продал {p['outcome']} «{p['title']}», вход {p['entry_price']:.2f} → выход {f['avg']:.2f}, PnL {pnl:+.2f}$")
    return True


def poll_trader(cfg, tr):
    trades = fetch_trades(tr["addr"])
    new = [t for t in trades if not is_seen(tr["addr"], _tx(t), t["token_id"])]
    if not new:
        return
    for d in group_trades(new):
        try:
            if d["side"] == "BUY":
                done = handle_buy(cfg, tr, d)
            elif d["side"] == "SELL":
                done = handle_sell(cfg, tr, d)
            else:
                done = True
        except Exception as e:
            log("error", f"{tr['name']} {d['side']} «{d['title']}»: {e!r} (повтор)")
            done = False
        if done:
            mark_seen(tr["addr"], d["tx"], d["token"])
            # все филлы этой группы совпадают по (tx, token) -> уже помечены


def poll_loop(cfg, stop):
    seed(cfg)
    while not stop.is_set():
        t0 = time.time()
        for tr in cfg["traders"]:
            if stop.is_set():
                return
            try:
                poll_trader(cfg, tr)
            except Exception as e:
                log("error", f"poll {tr['name']}: {e!r}")
            time.sleep(0.2)
        stop.wait(max(0.0, cfg["poll_seconds"] - (time.time() - t0)))


# ---------------- maintenance: resolution, MTM, daily ----------------
def check_resolutions():
    rows = q("SELECT DISTINCT condition_id FROM positions WHERE status='open'")
    n = 0
    for r in rows:
        cid = r["condition_id"]
        try:
            m = fetch_market(cid)
        except Exception as e:
            log("error", f"resolution {cid[:10]}: {e!r}")
            continue
        if not m or not m.get("closed"):
            continue
        win = [t["token_id"] for t in m.get("tokens", []) if t.get("winner")]
        if not win:
            continue
        for p in q("SELECT * FROM positions WHERE condition_id=? AND status='open'", (cid,)):
            ex = 1.0 if p["token_id"] in win else 0.0
            pnl = p["shares"] * ex - p["cost"] - p["fee_in"]
            cur = q("""UPDATE positions SET status='resolved',closed_at=?,exit_price=?,fee_out=0,pnl=?,close_reason='resolved'
                       WHERE id=? AND status='open'""", (int(time.time()), ex, pnl, p["id"]), write=True)
            if cur.rowcount:
                n += 1
                log("close", f"резолв «{p['title']}» ({p['trader']}): {p['outcome']} -> {ex:.0f}, PnL {pnl:+.2f}$")
                tg_send(f"🔴 Закрыто (резолв): {p['trader']} {p['outcome']} «{p['title']}», вход {p['entry_price']:.2f} → {ex:.0f}, PnL {pnl:+.2f}$")
        time.sleep(0.1)
    return n


def refresh_mtm():
    for r in q("SELECT DISTINCT token_id FROM positions WHERE status='open'"):
        try:
            bids, _ = fetch_book(r["token_id"])
            MTM[r["token_id"]] = (bids[0][0] if bids else 0.0, time.time())
        except Exception as e:
            log("error", f"mtm {r['token_id'][:10]}: {e!r}")
        time.sleep(0.1)
    MTM_STATE["ts"] = time.time()


def daily_summary_text():
    s = compute_stats()
    t = s["totals"]["all"]
    lines = ["📊 Дневная сводка (симуляция)",
             f"Всего: вложено ${t['invested']:.0f}, реализ. {t['realized']:+.2f}$, нереализ. {t['unrealized']:+.2f}$, ROI {t['roi']:.1f}%",
             f"Открыто {t['open']}, закрыто {t['closed']}, winrate {t['winrate']:.0f}%"]
    for g in ("core", "watch"):
        x = s["totals"][g]
        lines.append(f"{g}: PnL {x['realized'] + x['unrealized']:+.2f}$, откр. {x['open']}, закр. {x['closed']}")
    return "\n".join(lines)


def maint_loop(stop):
    last_res = last_mtm = last_disc = 0
    while not stop.is_set():
        now = time.time()
        try:
            if now - last_res >= 600:
                last_res = now
                check_resolutions()
            if now - last_mtm >= 120:
                last_mtm = now
                refresh_mtm()
            try:
                import live
                live.maintenance()
            except Exception as e:
                log("error", f"live maint: {e!r}")
            if _tg_token():
                if not tg_chat_id() and now - last_disc >= 60:
                    last_disc = now
                    tg_discover()
                try:
                    from zoneinfo import ZoneInfo
                    msk = datetime.now(ZoneInfo("Europe/Moscow"))
                    day = msk.strftime("%Y-%m-%d")
                    if msk.hour >= 9 and get_setting("last_summary") != day and tg_chat_id():
                        set_setting("last_summary", day)
                        tg_send(daily_summary_text())
                except Exception as e:
                    log("warn", f"daily summary: {e!r}")
        except Exception as e:
            log("error", f"maint: {e!r}")
        stop.wait(5)


# ---------------- stats ----------------
def metrics(rows):
    invested = sum(r["cost"] for r in rows)
    opn = [r for r in rows if r["status"] == "open"]
    cls = [r for r in rows if r["status"] != "open"]
    realized = sum(r["pnl"] or 0 for r in cls)
    unreal = 0.0
    for r in opn:
        m = MTM.get(r["token_id"])
        if m:
            unreal += r["shares"] * m[0] - r["cost"] - r["fee_in"]
    wins = sum(1 for r in cls if (r["pnl"] or 0) > 0)
    lags = [r["detect_lag_s"] for r in rows if r["detect_lag_s"] is not None]
    return {"invested": invested, "open_cost": sum(r["cost"] for r in opn), "realized": realized,
            "unrealized": unreal, "roi": ((realized + unreal) / invested * 100) if invested else 0.0,
            "winrate": (wins / len(cls) * 100) if cls else 0.0, "open": len(opn), "closed": len(cls),
            "avg_lag": (sum(lags) / len(lags)) if lags else 0.0}


def compute_stats():
    cfg = load_config()
    rows = [dict(r) for r in q("SELECT * FROM positions")]
    totals = {"all": metrics(rows),
              "core": metrics([r for r in rows if r["group"] == "core"]),
              "watch": metrics([r for r in rows if r["group"] == "watch"])}
    traders = []
    for tr in cfg["traders"]:
        m = metrics([r for r in rows if r["trader"] == tr["name"]])
        m.update(name=tr["name"], group=tr["group"])
        traders.append(m)
    opens = []
    for r in rows:
        if r["status"] == "open":
            m = MTM.get(r["token_id"])
            bid = m[0] if m else None
            r["bid"] = bid
            r["unrealized"] = (r["shares"] * bid - r["cost"] - r["fee_in"]) if bid is not None else None
            opens.append(r)
    opens.sort(key=lambda r: -r["opened_at"])
    closed = sorted([r for r in rows if r["status"] != "open"], key=lambda r: -(r["closed_at"] or 0))[:100]
    skips = [dict(r) for r in q("SELECT * FROM skips ORDER BY ts DESC LIMIT 50")]
    return {"mode": cfg["mode"], "now": int(time.time()), "mtm_ts": int(MTM_STATE["ts"]), "totals": totals,
            "traders": traders, "open": opens, "closed": closed, "skips": skips}
