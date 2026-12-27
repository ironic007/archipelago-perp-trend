#!/usr/bin/env python3
"""Archipelago Perp Trend live bot for predicted-perps-week-01.

Long/short trend basket over BTC/ETH/SOL perpetuals on predicted.gg.
Scoring is MPPM gamma=10 over UTC daily splits, which punishes a bad day
far more than it rewards a good one, so the book is deliberately steady:
multi-timeframe EMA trend (15m/1h/4h Kraken closes), volatility-targeted
sizing, gross exposure capped at 0.90x equity, each order sliced to at
most 20% of equity, a daily brake (halve risk at -0.8% on the UTC day,
flatten and halt at -1.5%), a daily profit lock, and a funding guard that
shrinks a position paying extreme hourly funding. Orders carry
mf1.<commit8>.<n> client ids; state and logs live outside the repo.
"""

import fcntl
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API_KEY = os.environ.get("CT_API_KEY", "")
COMMIT8 = os.environ.get("RACE_COMMIT8", "devlocal")
STATE_PATH = os.environ.get("STATE_FILE", "bot-state.json")
LOG_PATH = os.environ.get("LOG_FILE", "bot-log.jsonl")
STOP_PATH = os.environ.get("STOP_FILE", "STOP")
LOCK_PATH = os.environ.get("LOCK_FILE", "bot.lock")
DRY_RUN = os.environ.get("BOT_DRY_RUN", "") == "1"
ONE_TICK = os.environ.get("BOT_ONE_TICK", "") == "1"

VENUE = "https://api.predicted.gg/v1"
KRAKEN = "https://api.kraken.com/0/public/OHLC"
HYPERLIQUID = "https://api.hyperliquid.xyz/info"

RACE_OPEN = datetime(2026, 12, 26, 23, 48, tzinfo=timezone.utc).timestamp()
RACE_CLOSE = datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc).timestamp()
FLATTEN_FROM = RACE_CLOSE - 45 * 60
ASSURE_FROM = RACE_OPEN + 3.5 * 86400  # fills-gate assurance if still quiet

# symbol -> (kraken pair, hyperliquid coin, basket weight)
BASKET = {
    "BTC-PERP.HYPERLIQUID": ("XBTUSD", "BTC", 0.50),
    "ETH-PERP.HYPERLIQUID": ("ETHUSD", "ETH", 0.30),
    "SOL-PERP.HYPERLIQUID": ("SOLUSD", "SOL", 0.20),
}

TICK_SECONDS = 60
COOLDOWN_SECONDS = 30 * 60
MIN_ORDER_USD = 400.0
MAX_ORDER_FRAC = 0.20        # venue cap is 25% of equity; stay under it
BASE_GROSS_FRAC = 0.90       # steady book for gamma=10, never levered up
DAY_BRAKE_SOFT = -0.8        # % on the UTC day: cut gross hard
DAY_BRAKE_HARD = -1.5        # % on the UTC day: flatten, halt till tomorrow
DAY_LOCK_SOFT = 1.2          # % on the UTC day: protect the green day
DAY_LOCK_HARD = 2.0
POSITION_STOP_PCT = -2.0
FUNDING_EXTREME = 0.0005     # 0.05%/hour paid by our side: shrink target


def stamp(ts=None):
    moment = datetime.fromtimestamp(ts or time.time(), tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def emit(kind, **fields):
    row = {"ts": stamp(), "kind": kind}
    row.update(fields)
    line = json.dumps(row, sort_keys=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass
    print(line, flush=True)


DEFAULT_STATE = {
    "seq": 0,
    "pending": None,
    "last_order_at": {},
    "day_start_equity": {},   # "2026-12-27" (UTC) -> equity at first sight
    "halted_day": None,       # UTC date string halted by the hard brake
    "assure_sell_at": None,
    "assure_qty": 0.0,
    "last_hl_try": 0,
}


def load_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as handle:
            saved = json.load(handle)
    except (OSError, ValueError):
        saved = {}
    state = dict(DEFAULT_STATE)
    state.update({k: v for k, v in saved.items() if k in DEFAULT_STATE})
    return state


def save_state(state):
    tmp_path = STATE_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, sort_keys=True)
    os.replace(tmp_path, STATE_PATH)


class HttpProblem(Exception):
    def __init__(self, status, body):
        super().__init__(f"http {status}: {body[:200]}")
        self.status = status
        self.body = body


def http_json(url, method="GET", payload=None, auth=False, attempts=2):
    """JSON request with a short 8s timeout; retries transient failures."""
    data = json.dumps(payload).encode() if payload is not None else None
    last_error = None
    for attempt in range(attempts):
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        request.add_header("User-Agent", "archipelago-perp-trend/1.0")
        if auth:
            request.add_header("Authorization", "Bearer " + API_KEY)
        try:
            with urllib.request.urlopen(request, timeout=8) as response:
                raw = response.read().decode("utf-8", "replace")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as err:
            body = err.read().decode("utf-8", "replace")
            if err.code == 429 and attempt + 1 < attempts:
                wait = err.headers.get("Retry-After", "5")
                time.sleep(min(20.0, float(wait) if wait.isdigit() else 5.0))
                continue
            if err.code >= 500 and attempt + 1 < attempts:
                time.sleep(2.0 * (attempt + 1))
                continue
            raise HttpProblem(err.code, body)
        except (urllib.error.URLError, TimeoutError, ConnectionError,
                OSError) as err:
            last_error = err
            if attempt + 1 < attempts:
                time.sleep(2.0 * (attempt + 1))
    raise HttpProblem(0, f"network: {last_error!r}")


# --------------------------------------------------------------------------
# Signals: EMA trend on three timeframes + realised volatility
# --------------------------------------------------------------------------

def ema(values, span):
    if len(values) < span:
        return None
    weight = 2.0 / (span + 1.0)
    current = sum(values[:span]) / span
    for value in values[span:]:
        current = value * weight + current * (1.0 - weight)
    return current


def kraken_closes(pair, interval_minutes):
    url = f"{KRAKEN}?pair={pair}&interval={interval_minutes}"
    payload = http_json(url)
    if payload.get("error"):
        raise HttpProblem(0, f"kraken {pair}: {payload['error']}")
    series = None
    for key, value in (payload.get("result") or {}).items():
        if key != "last" and isinstance(value, list):
            series = value
            break
    if not series:
        raise HttpProblem(0, f"kraken {pair}: empty result")
    closes, now = [], time.time()
    for candle in series:
        if float(candle[0]) + interval_minutes * 60 <= now:
            closes.append(float(candle[4]))
    return closes


def realised_vol_pct(closes):
    """Stdev of 15m log returns over the last 32 closes, in percent."""
    tail = closes[-33:]
    if len(tail) < 10:
        return 0.30
    rets = [math.log(tail[i] / tail[i - 1]) for i in range(1, len(tail))
            if tail[i] > 0 and tail[i - 1] > 0]
    if len(rets) < 8:
        return 0.30
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(0.05, math.sqrt(var) * 100.0)


def read_signal(symbol):
    """Signed trend verdict in [-1, 1] plus a volatility size factor.

    15m EMA8/32 margin gives direction and strength; 1h EMA12/48 and
    4h EMA6/24 must not both oppose it. A margin under 0.10% is noise
    and reads flat, which keeps turnover (and fees/funding churn) low.
    """
    pair = BASKET[symbol][0]
    closes_15 = kraken_closes(pair, 15)
    closes_60 = kraken_closes(pair, 60)
    closes_240 = kraken_closes(pair, 240)
    fast, slow = ema(closes_15, 8), ema(closes_15, 32)
    hour_fast, hour_slow = ema(closes_60, 12), ema(closes_60, 48)
    quad_fast, quad_slow = ema(closes_240, 6), ema(closes_240, 24)
    if None in (fast, slow, hour_fast, hour_slow, quad_fast, quad_slow) \
            or slow <= 0:
        return {"symbol": symbol, "ok": False}
    margin_pct = (fast - slow) / slow * 100.0
    direction = 1 if margin_pct > 0 else -1
    agrees = sum(1 for f, s in ((hour_fast, hour_slow),
                                (quad_fast, quad_slow))
                 if (f > s) == (direction > 0))
    strength = min(1.0, abs(margin_pct) / 0.60)
    if abs(margin_pct) < 0.10 or agrees == 0:
        score = 0.0
    elif agrees == 1:
        score = direction * strength * 0.55
    else:
        score = direction * strength
    vol_pct = realised_vol_pct(closes_15)
    # Vol target: a calm 0.15%/15m tape sizes full, a wild 0.60% tape
    # sizes at a quarter. This is the gamma=10 steadiness lever.
    vol_factor = max(0.25, min(1.0, 0.15 / vol_pct))
    return {"symbol": symbol, "ok": True, "score": round(score, 4),
            "margin_pct": round(margin_pct, 4), "agrees": agrees,
            "vol_pct": round(vol_pct, 4),
            "vol_factor": round(vol_factor, 4),
            "last_close": closes_15[-1] if closes_15 else None}


def hyperliquid_context():
    """Mark price and hourly funding per coin from Hyperliquid itself."""
    payload = http_json(HYPERLIQUID, method="POST",
                        payload={"type": "metaAndAssetCtxs"})
    universe = payload[0].get("universe", [])
    contexts = payload[1]
    out = {}
    for meta, ctx in zip(universe, contexts):
        try:
            out[meta["name"]] = {
                "mark": float(ctx.get("markPx") or 0.0),
                "funding": float(ctx.get("funding") or 0.0),
            }
        except (TypeError, ValueError):
            continue
    return out


# --------------------------------------------------------------------------
# Venue reads and reconciliation
# --------------------------------------------------------------------------

def venue_account():
    data = http_json(VENUE + "/account", auth=True)
    account = data.get("account", data)
    equity = float(account.get("equity", 0.0))
    if equity <= 0:  # perp domain equity is the scored book
        for domain in account.get("domains", []):
            if domain.get("domain") == "crypto_perp":
                equity = float(domain.get("domain_equity", 0.0))
    return {"equity": equity, "cash": float(account.get("cash", 0.0))}


def venue_positions():
    """Open perp positions keyed by symbol; qty is signed (short < 0)."""
    data = http_json(VENUE + "/positions", auth=True)
    rows = data.get("items", data.get("positions",
                                      data if isinstance(data, list) else []))
    held = {}
    for row in rows:
        qty = float(row.get("qty", 0.0))
        if qty == 0:
            continue
        held[row.get("symbol")] = {
            "qty": qty,
            "qty_text": str(row.get("qty", "0")),
            "avg_cost": float(row.get("avg_cost", 0.0) or 0.0),
            "mark": float(row.get("mark_price", 0.0) or 0.0),
        }
    return held


def venue_orders():
    data = http_json(VENUE + "/orders?limit=200", auth=True)
    return data.get("items", data.get("orders",
                                      data if isinstance(data, list) else []))


def reconcile_seq(state):
    highest = int(state.get("seq", 0))
    for order in venue_orders():
        parts = str(order.get("client_order_id", "")).split(".")
        if len(parts) == 3 and parts[0] == "mf1" and parts[2].isdigit():
            highest = max(highest, int(parts[2]))
    if highest != state.get("seq"):
        state["seq"] = highest
        save_state(state)
    return highest


# --------------------------------------------------------------------------
# Orders: tagged, persisted before send, sliced under the venue cap
# --------------------------------------------------------------------------

def decimal_text(amount, places=2):
    text = f"{amount:.{places}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def place_order(state, symbol, side, notional=None, qty=None, reason=""):
    if DRY_RUN:
        emit("order_dry", symbol=symbol, side=side,
             notional=round(notional, 2) if notional else None,
             qty=qty, reason=reason)
        return True
    state["seq"] = int(state.get("seq", 0)) + 1
    body = {
        "client_order_id": f"mf1.{COMMIT8}.{state['seq']}",
        "symbol": symbol,
        "asset_class": "crypto",
        "side": side,
        "type": "market",
        "time_in_force": "gtc",
    }
    if qty is not None:
        body["qty"] = decimal_text(abs(qty), 8)
    else:
        body["notional"] = decimal_text(notional, 2)
    state["pending"] = body
    save_state(state)
    try:
        reply = http_json(VENUE + "/orders", method="POST", payload=body,
                          auth=True, attempts=1)
    except HttpProblem as err:
        emit("order_error", symbol=symbol, side=side, reason=reason,
             status=err.status, detail=err.body[:300],
             client_order_id=body["client_order_id"])
        if err.status and 400 <= err.status < 500 and err.status != 429:
            state["pending"] = None
            save_state(state)
        return False
    order = reply.get("order", reply)
    state["pending"] = None
    state["last_order_at"][symbol] = time.time()
    save_state(state)
    emit("order", symbol=symbol, side=side, reason=reason,
         client_order_id=body["client_order_id"],
         order_id=order.get("id"), status=order.get("status"),
         filled_qty=order.get("filled_qty"),
         notional=body.get("notional"), qty=body.get("qty"))
    return True


def replay_pending(state):
    pending = state.get("pending")
    if not pending:
        return
    known = {str(o.get("client_order_id")) for o in venue_orders()}
    if pending["client_order_id"] in known:
        emit("pending_confirmed", client_order_id=pending["client_order_id"])
        state["pending"] = None
        save_state(state)
        return
    emit("pending_replay", client_order_id=pending["client_order_id"])
    try:
        http_json(VENUE + "/orders", method="POST", payload=pending,
                  auth=True, attempts=1)
        state["pending"] = None
        save_state(state)
    except HttpProblem as err:
        emit("error", where="pending_replay", status=err.status,
             detail=err.body[:300])


def move_toward(state, symbol, current_usd, target_usd, equity, price,
                reason):
    """One sliced order moving signed exposure toward the target.

    Opening or adding (including opening a short) uses notional;
    reducing toward zero uses qty so the close can never overshoot
    into the opposite side. A flip crosses zero in two ticks.
    """
    if target_usd * current_usd < 0:
        target_usd = 0.0  # close first; re-enter next tick if still signalled
    delta = target_usd - current_usd
    if abs(delta) < MIN_ORDER_USD:
        return False
    cap = MAX_ORDER_FRAC * equity
    delta = max(-cap, min(cap, delta))
    reducing = abs(target_usd) < abs(current_usd) and current_usd != 0
    if reducing and price > 0:
        qty = min(abs(current_usd) / price, abs(delta) / price)
        if abs(delta) >= abs(current_usd) * 0.98:
            qty = abs(current_usd) / price
        side = "sell" if current_usd > 0 else "buy"
        return place_order(state, symbol, side, qty=qty, reason=reason)
    side = "buy" if delta > 0 else "sell"
    return place_order(state, symbol, side, notional=abs(delta),
                       reason=reason)


def flatten(state, held, marks, reason):
    done = 0
    for symbol, position in sorted(held.items()):
        price = position["mark"] or marks.get(symbol, {}).get("mark", 0.0)
        current = position["qty"] * price if price else 0.0
        if current and move_toward(state, symbol, current, 0.0,
                                   max(abs(current), MIN_ORDER_USD),
                                   price, reason):
            done += 1
        elif position["qty"]:
            side = "sell" if position["qty"] > 0 else "buy"
            if place_order(state, symbol, side, qty=abs(position["qty"]),
                           reason=reason):
                done += 1
    return done


# --------------------------------------------------------------------------
# Daily risk frame (UTC splits are the scoring unit)
# --------------------------------------------------------------------------

def gross_frac(day_return_pct):
    if day_return_pct <= DAY_BRAKE_HARD:
        return 0.0
    if day_return_pct <= DAY_BRAKE_SOFT:
        return BASE_GROSS_FRAC * 0.35
    if day_return_pct >= DAY_LOCK_HARD:
        return 0.10
    if day_return_pct >= DAY_LOCK_SOFT:
        return 0.25
    return BASE_GROSS_FRAC


def cooldown_clear(state, symbol, now):
    last = state.get("last_order_at", {}).get(symbol)
    return last is None or now - float(last) >= COOLDOWN_SECONDS


def targets_for(equity, signals, marks, gross):
    targets = {}
    for symbol, (_pair, coin, weight) in BASKET.items():
        signal = signals.get(symbol, {})
        if not signal.get("ok") or gross <= 0:
            targets[symbol] = 0.0
            continue
        target = (equity * gross * weight * signal["score"]
                  * signal["vol_factor"])
        funding = marks.get(symbol, {}).get("funding", 0.0)
        # Longs pay when funding > 0, shorts pay when funding < 0.
        pays = (target > 0 and funding > FUNDING_EXTREME) or \
               (target < 0 and funding < -FUNDING_EXTREME)
        if pays:
            target *= 0.4
        targets[symbol] = target
    return targets


def maybe_assure_fills(state, now, held, marks, equity):
    """Tiny round-trip only if the 10-fill gate is still in doubt late."""
    sell_at = state.get("assure_sell_at")
    if sell_at and now >= sell_at:
        position = held.get("BTC-PERP.HYPERLIQUID")
        if position and position["qty"] > 0:
            qty = min(position["qty"], float(state.get("assure_qty") or 0))
            if qty > 0:
                place_order(state, "BTC-PERP.HYPERLIQUID", "sell", qty=qty,
                            reason="assure_sell")
        state["assure_sell_at"] = None
        state["assure_qty"] = 0.0
        save_state(state)
        return True
    if now >= ASSURE_FROM and int(state["seq"]) < 10 and not sell_at \
            and "BTC-PERP.HYPERLIQUID" not in held:
        amount = min(600.0, 0.006 * equity)
        price = marks.get("BTC-PERP.HYPERLIQUID", {}).get("mark", 0.0)
        if price > 0 and place_order(state, "BTC-PERP.HYPERLIQUID", "buy",
                                     notional=amount, reason="assure_buy"):
            state["assure_sell_at"] = now + 20 * 60
            state["assure_qty"] = amount / price
            save_state(state)
        return True
    return False


def run_tick(state, now):
    if os.path.exists(STOP_PATH):
        if not DRY_RUN:
            held = venue_positions()
            if held:
                flatten(state, held, {}, "stop_file")
        emit("stop", reason="stop_file")
        return False
    if now >= RACE_CLOSE + 300:
        emit("stop", reason="race_over")
        return False

    if DRY_RUN and not API_KEY:
        equity, held = 100000.0, {}
    else:
        equity = venue_account()["equity"]
        held = venue_positions()
    if equity <= 0:
        emit("error", where="tick", detail="equity unavailable")
        return True

    day = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
    starts = state["day_start_equity"]
    if day not in starts:
        starts[day] = equity
        save_state(state)
        emit("day_start", day=day, equity=round(equity, 2))
    day_return = (equity / starts[day] - 1.0) * 100.0

    context = {}
    if now - float(state.get("last_hl_try") or 0) >= 3600:
        state["last_hl_try"] = now
        save_state(state)
        try:
            context = hyperliquid_context()
        except Exception as err:
            # Funding/mark feed is a guard, not a dependency: Kraken
            # closes price the book when Hyperliquid is unreachable.
            emit("error", where="hyperliquid", detail=repr(err)[:200])
    marks = {symbol: context.get(coin, {})
             for symbol, (_p, coin, _w) in BASKET.items()}

    signals = {}
    for symbol in BASKET:
        try:
            signals[symbol] = read_signal(symbol)
        except Exception as err:
            signals[symbol] = {"symbol": symbol, "ok": False}
            emit("error", where=f"signal:{symbol}", detail=repr(err)[:200])

    gross = gross_frac(day_return)
    halted = state.get("halted_day") == day
    current = {}
    for symbol in BASKET:
        position = held.get(symbol)
        price = (position["mark"] if position else 0.0) \
            or marks.get(symbol, {}).get("mark", 0.0) \
            or signals.get(symbol, {}).get("last_close") or 0.0
        current[symbol] = position["qty"] * price if position and price \
            else 0.0

    emit("tick", day=day, equity=round(equity, 2),
         day_ret_pct=round(day_return, 4), gross_frac=gross,
         halted=halted, seq=state["seq"],
         held={s: round(v, 2) for s, v in current.items() if v},
         signals={s: {"score": g.get("score"),
                      "margin_pct": g.get("margin_pct"),
                      "vol_factor": g.get("vol_factor")}
                  for s, g in signals.items()},
         funding={s: marks.get(s, {}).get("funding") for s in BASKET})

    if now >= FLATTEN_FROM:
        if held:
            flatten(state, held, marks, "final_flatten")
        return True

    if day_return <= DAY_BRAKE_HARD and not halted:
        state["halted_day"] = day
        save_state(state)
        emit("brake", day=day, day_ret_pct=round(day_return, 4))
        if held:
            flatten(state, held, marks, "brake_flatten")
        return True
    if halted:
        return True

    if maybe_assure_fills(state, now, held, marks, equity):
        return True

    targets = targets_for(equity, signals, marks, gross)
    for symbol in sorted(BASKET):
        position = held.get(symbol)
        price = (position["mark"] if position else 0.0) \
            or marks.get(symbol, {}).get("mark", 0.0) \
            or signals.get(symbol, {}).get("last_close") or 0.0
        # Per-position stop bypasses the cooldown.
        if position and position["avg_cost"] > 0 and price > 0:
            side_sign = 1 if position["qty"] > 0 else -1
            pnl_pct = side_sign * (price / position["avg_cost"] - 1) * 100
            if pnl_pct <= POSITION_STOP_PCT:
                move_toward(state, symbol, current[symbol], 0.0, equity,
                            price, "position_stop")
                continue
        gap = targets[symbol] - current[symbol]
        if abs(gap) < max(MIN_ORDER_USD, 0.015 * equity):
            continue
        reducing = abs(targets[symbol]) < abs(current[symbol])
        if not reducing and not cooldown_clear(state, symbol, now):
            continue
        move_toward(state, symbol, current[symbol], targets[symbol],
                    equity, price, "rebalance")
    return True


def main():
    if not API_KEY and not DRY_RUN:
        emit("error", where="startup", detail="CT_API_KEY missing")
        return 2
    lock_handle = open(LOCK_PATH, "w")
    try:
        fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        emit("error", where="startup", detail="another instance holds lock")
        return 3
    state = load_state()
    emit("start", commit8=COMMIT8, seq=state["seq"], dry_run=DRY_RUN,
         pid=os.getpid())
    if not DRY_RUN:
        try:
            replay_pending(state)
            reconcile_seq(state)
            held = venue_positions()
            emit("reconciled", seq=state["seq"],
                 held={s: p["qty"] for s, p in held.items()})
        except Exception as err:
            emit("error", where="startup_reconcile", detail=repr(err)[:300])
    while True:
        started = time.time()
        try:
            keep_going = run_tick(state, started)
        except Exception as err:
            emit("error", where="tick", detail=repr(err)[:300])
            keep_going = True
        if not keep_going or ONE_TICK:
            return 0
        time.sleep(max(5.0, TICK_SECONDS - (time.time() - started)))


if __name__ == "__main__":
    sys.exit(main())
