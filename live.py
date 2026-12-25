"""Реальный режим (live) поверх бумажной симуляции. Любая ошибка здесь ловится и не должна ронять paper."""
import math, os, threading, time, json
from datetime import datetime, timedelta, timezone

import requests

import core
from core import q, log, tg_send

HOST = "https://clob.polymarket.com"
CHAIN_ID = 137
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
MSK = timezone(timedelta(hours=3))

_lk = threading.RLock()
_client = None
_geo = None          # None или текст причины блокировки
_manual = False
_halt_day = None     # дата МСК, на которую сработал дневной стоп
_halt_notified = None
_last_geo = 0
_wallet = None
STATUS = {"state": "off", "reason": "", "updated": 0}

SCHEMA = """
CREATE TABLE IF NOT EXISTS live_positions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, trader TEXT, token_id TEXT, condition_id TEXT, title TEXT, outcome TEXT,
  opened_at INTEGER, trader_price REAL, entry_price REAL, shares REAL, cost REAL, buy_order_id TEXT,
  status TEXT, closed_at INTEGER, exit_price REAL, proceeds REAL, pnl REAL, close_reason TEXT, error TEXT);
CREATE INDEX IF NOT EXISTS ix_lpos ON live_positions(token_id, status);
"""
_schema_done = False


def _schema():
    global _schema_done
    if not _schema_done:
        core.db().executescript(SCHEMA)
        core.db().commit()
        _schema_done = True


def _cfg():
    return core.load_config().get("live") or {}


def _has_keys():
    return bool(os.environ.get("POLY_PRIVATE_KEY"))


def _day_msk(ts=None):
    return datetime.fromtimestamp(ts or time.time(), MSK).strftime("%Y-%m-%d")


def _midnight_msk_ts():
    n = datetime.now(MSK)
    return int(n.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def _set(state, reason=""):
    if STATUS["state"] != state or STATUS["reason"] != reason:
        STATUS.update(state=state, reason=reason, updated=int(time.time()))
        try:
            core.set_setting("live_status", json.dumps(STATUS, ensure_ascii=False))
        except Exception:
            pass
        log("live", f"состояние: {state}" + (f" ({reason})" if reason else ""))


def recompute_state():
    """Единая точка расчёта state из всех блокировок."""
    global _halt_day
    cfg = _cfg()
    if _halt_day and _halt_day != _day_msk():
        _halt_day = None  # новые сутки по МСК
    if not cfg.get("enabled"):
        _set("off", "live.enabled=false")
    elif not _has_keys():
        _set("no_keys", "не задан POLY_PRIVATE_KEY")
    elif _geo:
        _set("geoblocked", _geo)
    elif _manual:
        _set("stopped_manual", "остановлено вручную")
    elif _halt_day:
        _set("halted_daily_loss", "дневной лимит убытка достигнут, до полуночи МСК")
    else:
        _set("active", "")
    return STATUS["state"]


def init():
    """Вызывается при старте main."""
    global _manual
    try:
        _schema()
        _manual = core.get_setting("live_manual_stop") == "1"
        if _cfg().get("enabled"):
            check_geoblock()
        recompute_state()
    except Exception as e:
        log("error", f"live init: {e!r}")


def check_geoblock():
    global _geo, _last_geo
    _last_geo = time.time()
    try:
        r = requests.get("https://polymarket.com/api/geoblock", headers=UA, timeout=15)
        r.raise_for_status()
        j = r.json()
        if j.get("blocked"):
            _geo = f"Polymarket блокирует регион {j.get('country') or '?'}"
        else:
            _geo = None
        recompute_state()
        return {"blocked": bool(j.get("blocked")), "country": j.get("country"), "state": STATUS["state"]}
    except Exception as e:
        log("warn", f"live geoblock check: {e!r}")
        return {"error": repr(e)}


def stop_manual():
    global _manual
    _manual = True
    core.set_setting("live_manual_stop", "1")
    recompute_state()


def start_manual():
    global _manual, _halt_day
    _manual = False
    core.set_setting("live_manual_stop", "0")
    recompute_state()


def wallet_address():
    global _wallet
    f = os.environ.get("POLY_FUNDER")
    if f:
        return f
    if _wallet is None and _has_keys():
        try:
            from eth_account import Account
            _wallet = Account.from_key(os.environ["POLY_PRIVATE_KEY"]).address
        except Exception:
            _wallet = ""
    return _wallet or None


_VER_CACHE = {}  # token_id -> рабочий вариант


def _variants(token_id):
    """Варианты (имя, опции). Для смарт-кошелька (POLY_1271) Polymarket принимает подпись каждого
    рынка только для одной версии биржи, и угадать её по neg_risk нельзя (проверено 2026-12-15)."""
    from py_clob_client_v2.clob_types import PartialCreateOrderOptions as PO
    if int(os.environ.get("POLY_SIGNATURE_TYPE") or 0) != 3:
        return [("auto", None)]
    allv = [("v3", PO(version=3)), ("v2", PO(version=2, neg_risk=False)), ("v2nr", PO(version=2, neg_risk=True))]
    first = _VER_CACHE.get(token_id)
    return sorted(allv, key=lambda x: x[0] != first)


def _post_market(c, args, token_id):
    """create+post FOK с перебором версий при ошибке подписи. Отклонённая подпись = ордер не создан."""
    from py_clob_client_v2.clob_types import OrderType
    last = None
    for name, opt in _variants(token_id):
        try:
            order = c.create_market_order(args, opt)
            resp = c.post_order(order, OrderType.FOK)
            _VER_CACHE[token_id] = name
            return resp
        except Exception as e:
            if "POLY_1271" in str(e) or "signature" in str(e).lower():
                last = e
                continue
            _VER_CACHE[token_id] = name  # подпись принята, ошибка другая (нет ликвидности и т.п.)
            raise
    raise last


def _get_client():
    global _client
    with _lk:
        if _client is None:
            from py_clob_client_v2.client import ClobClient
            key = os.environ["POLY_PRIVATE_KEY"]
            funder = os.environ.get("POLY_FUNDER") or None
            sig = int(os.environ.get("POLY_SIGNATURE_TYPE") or (1 if funder else 0))
            c = ClobClient(HOST, chain_id=CHAIN_ID, key=key, signature_type=sig, funder=funder)
            c.set_api_creds(c.create_or_derive_api_key())
            _client = c
        return _client


def _f(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _tick_up(p):
    return min(0.99, math.ceil(round(p / 0.01, 6)) * 0.01)


def _result(client, resp, side):
    """-> (shares, usd) исполненного ордера или (0,0). BUY: making=USD, taking=shares; SELL наоборот."""
    if not isinstance(resp, dict) or not resp.get("success", False):
        return 0.0, 0.0, (resp.get("errorMsg") if isinstance(resp, dict) else str(resp)) or "order rejected"
    making, taking = _f(resp.get("makingAmount")), _f(resp.get("takingAmount"))
    if making <= 0 or taking <= 0:
        oid = resp.get("orderID")
        if oid:
            o = client.get_order(oid) or {}
            sm = _f(o.get("size_matched"))
            pr = _f(o.get("price"))
            if sm > 0 and pr > 0:
                return sm, sm * pr, ""
        return 0.0, 0.0, f"не исполнен (status={resp.get('status')})"
    shares, usd = (taking, making) if side == "BUY" else (making, taking)
    return shares, usd, ""


def _today_pnl():
    t0 = _midnight_msk_ts()
    realized = sum(r["pnl"] or 0 for r in q(
        "SELECT pnl FROM live_positions WHERE status IN ('closed','resolved') AND closed_at>=?", (t0,)))
    unreal = 0.0
    for r in q("SELECT * FROM live_positions WHERE status='open' AND opened_at>=?", (t0,)):
        m = core.MTM.get(r["token_id"])
        if m:
            unreal += r["shares"] * m[0] - r["cost"]
    return realized + unreal


def _check_daily_limit():
    global _halt_day, _halt_notified
    lim = _cfg().get("daily_loss_limit_usd", 25)
    pnl = _today_pnl()
    if pnl <= -lim and not _halt_day:
        _halt_day = _day_msk()
        recompute_state()
        if _halt_notified != _halt_day:
            _halt_notified = _halt_day
            log("live", f"дневной стоп: PnL сегодня {pnl:+.2f}$ ≤ -{lim}$")
            tg_send(f"⚠️ LIVE: дневной лимит убытка достигнут ({pnl:+.2f}$ ≤ -{lim}$). Новые входы остановлены до полуночи МСК.")
    return pnl


def live_buy(cfg, tr, d, paper_fill, asks=None):
    """Вызывается после успешного бумажного открытия. Не бросает исключений."""
    try:
        lc = cfg.get("live") or {}
        if not lc.get("enabled") or tr["name"] not in lc.get("traders", []):
            return
        recompute_state()
        if STATUS["state"] != "active":
            return
        _schema()
        name, title = tr["name"], d["title"]
        with _lk:
            if q("SELECT 1 FROM live_positions WHERE trader=? AND token_id=? AND status='open'", (name, d["token"])):
                return
            if q("SELECT COUNT(*) c FROM live_positions WHERE status='open'")[0]["c"] >= lc.get("max_open_positions", 20):
                log("live", f"пропуск {name} «{title}»: достигнут live max_open_positions")
                return
            if _check_daily_limit() <= -lc.get("daily_loss_limit_usd", 25):
                return
            slip = lc.get("max_slippage_vs_trader", 0.03)
            if asks is None:
                asks = core.fetch_book(d["token"])[1]
            if not asks:
                log("live", f"пропуск {name} «{title}»: пустой ask-стакан")
                return
            best = asks[0][0]
            if best > d["price"] + slip + 1e-9:
                log("live", f"пропуск {name} «{title}»: ask {best:.3f} > цена трейдера {d['price']:.3f}+{slip}")
                return
            limit = _tick_up(d["price"] + slip)
            stake = float(lc.get("stake_usd", 5))
            now = int(time.time())
            oid, err, shares, usd = None, "", 0.0, 0.0
            try:
                from py_clob_client_v2.clob_types import MarketOrderArgsV2 as MarketOrderArgs, OrderType
                from py_clob_client_v2.order_builder.constants import BUY
                c = _get_client()
                resp = _post_market(c, MarketOrderArgs(token_id=d["token"], amount=stake, side=BUY,
                                                       price=limit, order_type=OrderType.FOK), d["token"])
                oid = resp.get("orderID") if isinstance(resp, dict) else None
                shares, usd, err = _result(c, resp, "BUY")
            except Exception as e:
                err = repr(e)[:300]
            if shares > 0 and usd > 0:
                avg = usd / shares
                q("""INSERT INTO live_positions(trader,token_id,condition_id,title,outcome,opened_at,trader_price,entry_price,
                     shares,cost,buy_order_id,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,'open')""",
                  (name, d["token"], d["cid"], title, d["outcome"], now, d["price"], avg, shares, usd, oid), write=True)
                log("live", f"ВХОД {name} {d['outcome']} «{title}»: {shares:.2f} акций по {avg:.3f}, ${usd:.2f}")
                tg_send(f"💰 LIVE вход: {name} {d['outcome']} «{title}» по {avg:.2f}, ${usd:.2f}")
            else:
                q("""INSERT INTO live_positions(trader,token_id,condition_id,title,outcome,opened_at,trader_price,entry_price,
                     shares,cost,buy_order_id,status,error) VALUES(?,?,?,?,?,?,?,?,0,0,?,'failed',?)""",
                  (name, d["token"], d["cid"], title, d["outcome"], now, d["price"], None, oid, err), write=True)
                log("live", f"вход не исполнен {name} «{title}»: {err}")
    except Exception as e:
        log("error", f"live_buy: {e!r}")


def _sell(p, reason):
    """Продать позицию целиком. True если закрыта."""
    from py_clob_client_v2.clob_types import MarketOrderArgsV2 as MarketOrderArgs, OrderType
    from py_clob_client_v2.order_builder.constants import SELL
    c = _get_client()
    amount = math.floor(p["shares"] * 100 + 1e-9) / 100
    try:
        from core import fetch_book
        bids, _ = fetch_book(p["token_id"])
        best = max((b[0] for b in bids), default=0.0)
        if best <= 0:
            raise RuntimeError("пустой bid-стакан")
        floor = max(0.01, math.floor((best - 0.05) * 100) / 100)
        resp = _post_market(c, MarketOrderArgs(token_id=p["token_id"], amount=amount, side=SELL,
                                               price=floor, order_type=OrderType.FOK), p["token_id"])
        shares, usd, err = _result(c, resp, "SELL")
    except Exception as e:
        shares, usd, err = 0.0, 0.0, repr(e)[:300]
    if shares <= 0:
        q("UPDATE live_positions SET close_reason='sell_pending',error=? WHERE id=? AND status='open'", (err, p["id"]), write=True)
        log("live", f"продажа «{p['title']}» не удалась ({err}), повтор в след. цикле")
        return False
    pnl = usd - p["cost"]
    q("""UPDATE live_positions SET status='closed',closed_at=?,exit_price=?,proceeds=?,pnl=?,close_reason=?,error=NULL
         WHERE id=? AND status='open'""", (int(time.time()), usd / shares, usd, pnl, reason, p["id"]), write=True)
    log("live", f"ВЫХОД {p['trader']} «{p['title']}»: {shares:.2f} акций по {usd / shares:.3f}, PnL {pnl:+.2f}$")
    tg_send(f"💰 LIVE выход: {p['trader']} {p['outcome']} «{p['title']}», вход {p['entry_price']:.2f} → {usd / shares:.2f}, PnL {pnl:+.2f}$")
    return True


def live_sell(tr, token):
    """Трейдер продал токен: закрываем нашу live позицию (если есть). Не бросает исключений."""
    try:
        if not _cfg().get("enabled") or not _has_keys():
            return
        _schema()
        with _lk:
            for p in q("SELECT * FROM live_positions WHERE trader=? AND token_id=? AND status='open'", (tr["name"], token)):
                _sell(p, "trader_sold")
    except Exception as e:
        log("error", f"live_sell: {e!r}")


def _retry_sells():
    for p in q("SELECT * FROM live_positions WHERE status='open' AND close_reason='sell_pending'"):
        _sell(p, "trader_sold")


def _check_resolutions():
    for r in q("SELECT DISTINCT condition_id FROM live_positions WHERE status='open'"):
        cid = r["condition_id"]
        try:
            m = core.fetch_market(cid)
        except Exception as e:
            log("error", f"live resolution {cid[:10]}: {e!r}")
            continue
        if not m or not m.get("closed"):
            continue
        win = [t["token_id"] for t in m.get("tokens", []) if t.get("winner")]
        if not win:
            continue
        for p in q("SELECT * FROM live_positions WHERE condition_id=? AND status='open'", (cid,)):
            ex = 1.0 if p["token_id"] in win else 0.0
            proceeds = p["shares"] * ex
            pnl = proceeds - p["cost"]
            cur = q("""UPDATE live_positions SET status='resolved',closed_at=?,exit_price=?,proceeds=?,pnl=?,close_reason='resolved'
                       WHERE id=? AND status='open'""", (int(time.time()), ex, proceeds, pnl, p["id"]), write=True)
            if cur.rowcount:
                note = " Выигрыш нужно забрать (Redeem) на polymarket.com" if ex > 0 else ""
                log("live", f"резолв «{p['title']}» ({p['trader']}): {p['outcome']} -> {ex:.0f}, PnL {pnl:+.2f}$.{note}")
                tg_send(f"💰 LIVE резолв: {p['trader']} {p['outcome']} «{p['title']}» → {ex:.0f}, PnL {pnl:+.2f}$.{note}")
        time.sleep(0.1)


_last_res = 0


def maintenance():
    """Вызывается из maint_loop каждые ~5 с. Не бросает исключений."""
    global _last_res
    try:
        if not _cfg().get("enabled"):
            return
        _schema()
        if time.time() - _last_geo >= 3600:
            check_geoblock()
        if _has_keys() and STATUS["state"] not in ("off", "no_keys", "geoblocked"):
            with _lk:
                _retry_sells()
        if time.time() - _last_res >= 600:
            _last_res = time.time()
            _check_resolutions()
        if _cfg().get("enabled"):
            _check_daily_limit()
        recompute_state()
    except Exception as e:
        log("error", f"live maintenance: {e!r}")


_bal = {"v": None, "ts": 0.0, "err": None}
_bal_lk = threading.Lock()


def get_balance():
    """-> (balance_usd|None, error|None). Кеш 30 с; при ошибке — последнее значение."""
    if not _has_keys():
        return None, None
    with _bal_lk:
        if time.time() - _bal["ts"] < 30:
            return _bal["v"], _bal["err"]
        _bal["ts"] = time.time()  # и при ошибке не долбим клиент чаще раза в 30 с
        try:
            from py_clob_client_v2.clob_types import BalanceAllowanceParams, AssetType
            r = _get_client().get_balance_allowance(BalanceAllowanceParams(asset_type=AssetType.COLLATERAL))
            _bal["v"] = int(r["balance"]) / 1e6
            _bal["err"] = None
        except Exception as e:
            _bal["err"] = repr(e)[:200]
        return _bal["v"], _bal["err"]


def _agg(rs):
    """Агрегаты по списку позиций (без failed)."""
    cl = [r for r in rs if r["status"] != "open"]
    op = [r for r in rs if r["status"] == "open"]
    inv = sum(r["cost"] or 0 for r in rs)
    real = sum(r["pnl"] or 0 for r in cl)
    unr = sum(r.get("unrealized") or 0 for r in op)
    tot = real + unr
    return {"invested": inv, "realized": real, "unrealized": unr, "total_pnl": tot,
            "roi": tot / inv * 100 if inv > 0 else 0.0,
            "winrate": len([r for r in cl if (r["pnl"] or 0) > 0]) / len(cl) * 100 if cl else 0.0,
            "open": len(op), "closed": len(cl)}


def api_state():
    _schema()
    lc = _cfg()
    rows = [dict(r) for r in q("SELECT * FROM live_positions WHERE status!='failed'")]
    opens = []
    for r in rows:
        if r["status"] == "open":
            m = core.MTM.get(r["token_id"])
            r["bid"] = m[0] if m else None
            r["unrealized"] = (r["shares"] * m[0] - r["cost"]) if m else None
            opens.append(r)
    opens.sort(key=lambda r: -r["opened_at"])
    done = sorted([r for r in rows if r["status"] != "open"], key=lambda r: -(r["closed_at"] or 0))
    closed = done[:100]
    failed = [dict(r) for r in q("SELECT * FROM live_positions WHERE status='failed' ORDER BY id DESC LIMIT 50")]
    nfailed = q("SELECT COUNT(*) c FROM live_positions WHERE status='failed'")[0]["c"]
    curve, cum = [], 0.0
    for r in reversed(done):
        if r["closed_at"]:
            cum += r["pnl"] or 0
            curve.append({"ts": r["closed_at"], "cum_pnl": cum})
    slips = [r["entry_price"] - r["trader_price"] for r in rows
             if r["entry_price"] is not None and r["trader_price"] is not None]
    stats = _agg(rows)
    stats["failed"] = nfailed
    stats["pnl_today"] = _today_pnl()
    stats["avg_entry_slippage"] = sum(slips) / len(slips) if slips else None
    per = []
    for name in sorted({r["trader"] for r in rows}):
        a = _agg([r for r in rows if r["trader"] == name])
        a["name"] = name
        per.append(a)
    per.sort(key=lambda a: -a["total_pnl"])
    stats["per_trader"] = per
    bal, berr = get_balance()
    open_val = sum(r["shares"] * r["bid"] for r in opens if r.get("bid") is not None)
    return {"state": STATUS["state"], "reason": STATUS["reason"], "updated": STATUS["updated"],
            "stake": lc.get("stake_usd"), "daily_limit": lc.get("daily_loss_limit_usd"),
            "traders": lc.get("traders", []), "pnl_today": stats["pnl_today"],
            "balance": bal, "balance_error": berr,
            "portfolio": (bal + open_val) if bal is not None else None,
            "open_value": open_val,
            "stats": stats, "curve": curve,
            "open": opens, "closed": closed, "failed": failed,
            "totals": {"invested": stats["invested"], "realized": stats["realized"],
                       "unrealized": stats["unrealized"], "open": stats["open"], "closed": stats["closed"]},
            "wallet": wallet_address()}
