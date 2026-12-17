"""
REAL-MONEY executor for the settlement-aware late-window strategy. Off and dry-run by default.

Hard rules (each enforced in code, in this order, before any order can be sent):
  1. settings.BTC_LIVE_TRADING_ENABLED  AND  the DB switch (BtcLiveTradingState.enabled)  -- two independent switches.
  2. Not halted; the existing circuit breaker (daily loss, drawdown) passes.
  3. Total live loss limit: net realized live P&L must stay above -BTC_LIVE_TOTAL_LOSS_LIMIT, counting the worst case of
     any open trade and of this one. Reaching the limit HALTS trading until `live_switch reset`.
  4. Exactly ONE contract per window, and price + fee must be <= BTC_LIVE_MAX_SPEND_PER_WINDOW ($1.00).
  5. No duplicate: local DB check AND Kalshi's own order list (fails closed) AND a deterministic client_order_id.
  6. Net edge after fee still >= BTC_LATE_MIN_NET_EDGE at the price we actually pay; price <= BTC_LATE_MAX_ENTRY_PRICE.
  7. An unfilled order is cancelled after BTC_LIVE_LATE_WAIT_SECONDS (and always before the window closes).
DRY_RUN=True (default) stops after step 6 and only logs what it would have done.
"""
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional

from backend.config import settings
from backend.models.database import SessionLocal, BtcLiveTrade, BtcLiveTradingState
from backend.btcmarket.fees import trade_fee
from backend.core.btc_late_window import evaluate_late_window
from backend.core.btc_live_trading import (
    _client, _get_or_create_state, _check_circuit_breaker, _existing_order_for_ticker,
    _client_order_id_for, get_available_balance_usd, settle_live_trades,
)
from backend.core.notify import notify, GREEN, RED, AMBER, BLUE

logger = logging.getLogger("trading_bot")
CONTRACTS = 1
_dry_run_logged = set()


def _total_loss_check(db, new_risk: float):
    """Returns (halt_reason, skip_reason). halt = limit already reached (permanent); skip = this trade could breach it."""
    limit = abs(settings.BTC_LIVE_TOTAL_LOSS_LIMIT)
    settled = db.query(BtcLiveTrade).filter(BtcLiveTrade.settled == True, BtcLiveTrade.pnl.isnot(None)).all()
    realized = sum(t.pnl for t in settled)
    if realized <= -limit:
        return f"total live loss ${-realized:.2f} reached the ${limit:.2f} limit", None
    open_ = db.query(BtcLiveTrade).filter(BtcLiveTrade.settled == False, BtcLiveTrade.filled_contracts > 0).all()
    open_risk = sum((t.filled_contracts or 0) * (t.avg_fill_price or 0) + (t.fee or 0) for t in open_)
    if realized - open_risk - new_risk <= -limit:
        return None, f"worst case ${realized - open_risk - new_risk:.2f} would breach -${limit:.2f}"
    return None, None


async def _wait_for_fill(order_id: str, close_time: datetime) -> dict:
    """Poll until filled, wait budget spent, or 2 s before close. Cancels if unfilled; re-reads the final state."""
    deadline = min(datetime.utcnow() + timedelta(seconds=settings.BTC_LIVE_LATE_WAIT_SECONDS), close_time - timedelta(seconds=2))
    while True:
        order = (lambda r: r.get("order", r))(await _client.get_order(order_id))
        filled = float(order.get("fill_count_fp") or 0)
        if order.get("status") == "executed" or (float(order.get("remaining_count_fp") or 0) == 0 and filled > 0):
            return {"filled": filled, "order": order, "cancelled": False}
        if datetime.utcnow() >= deadline:
            try:
                await _client.cancel_order(order_id)
            except Exception as e:
                logger.warning(f"Cancel failed for {order_id}: {e}")
            final = (lambda r: r.get("order", r))(await _client.get_order(order_id))  # it may have filled during the cancel
            return {"filled": float(final.get("fill_count_fp") or 0), "order": final, "cancelled": True}
        await asyncio.sleep(1.0)


async def generate_live_late_window_trade() -> Optional[dict]:
    if not settings.BTC_LIVE_TRADING_ENABLED:
        return None  # code-level switch: nothing below runs

    d = await evaluate_late_window()
    if not d or not d["best_side"] or d["net_edge"] is None:
        return None
    ticker, side, close_time = d["ticker"], d["best_side"], d["close_time"]
    ask = d["yes_ask"] if side == "yes" else d["no_ask"]
    if not ask or ask > settings.BTC_LATE_MAX_ENTRY_PRICE or d["net_edge"] < settings.BTC_LATE_MIN_NET_EDGE:
        return None

    price_cents = max(1, min(99, int(round(ask * 100))))
    price = price_cents / 100.0
    fee = trade_fee(CONTRACTS, price)
    cost = price * CONTRACTS + fee
    if cost > settings.BTC_LIVE_MAX_SPEND_PER_WINDOW:
        return None
    p_side = d["fair_yes"] if side == "yes" else 1 - d["fair_yes"]
    if p_side - price - fee < settings.BTC_LATE_MIN_NET_EDGE:
        return None

    if settings.BTC_LIVE_DRY_RUN:
        if ticker not in _dry_run_logged:
            _dry_run_logged.add(ticker)
            logger.info(f"LIVE DRY-RUN (no order placed): would buy 1 {side.upper()} {ticker} @ {price_cents}c "
                        f"(cost ${cost:.2f}) | fair {p_side:.1%} | {d['seconds_remaining']:.0f}s left")
        return None

    db = SessionLocal()
    try:
        state = _get_or_create_state(db)
        if not state.enabled:
            return None  # DB kill switch off
        if db.query(BtcLiveTrade).filter(BtcLiveTrade.ticker == ticker).first():
            return None

        balance = await get_available_balance_usd()
        halt = _check_circuit_breaker(db, state, balance)
        total_halt, skip = _total_loss_check(db, cost)
        halt = halt or total_halt
        db.commit()
        if halt:
            if state.halted_at is None:
                state.halted_at, state.halted_reason = datetime.utcnow(), halt
                db.commit()
                logger.error(f"BTC LIVE TRADING HALTED: {halt}")
                await notify("LIVE TRADING HALTED", f"{halt}\nNo further real orders until you run `live_switch reset`.", RED)
            return None
        if skip:
            logger.warning(f"Live trade skipped: {skip}")
            return None
        if cost > balance:
            logger.warning(f"Live trade cost ${cost:.2f} exceeds balance ${balance:.2f}")
            return None
        if await _existing_order_for_ticker(ticker):
            return None

        client_order_id = _client_order_id_for(ticker)
        try:
            response = await _client.place_order(ticker=ticker, side=side, count=CONTRACTS,
                                                 price_cents=price_cents, client_order_id=client_order_id)
        except Exception as e:
            logger.error(f"LIVE order placement FAILED for {ticker}: {e}")
            return None
        order = response.get("order", response)
        order_id = order.get("order_id") or order.get("id")

        trade = BtcLiveTrade(ticker=ticker, client_order_id=client_order_id, order_id=order_id, entry_time=datetime.utcnow(),
                             close_time=close_time, direction=side, limit_price=price, target_contracts=CONTRACTS,
                             model_probability=d["fair_yes"], market_probability=ask, edge=p_side - price,
                             order_status="resting")
        db.add(trade)
        db.commit()

        result = await _wait_for_fill(order_id, close_time)
        filled = result["filled"]
        trade.filled_contracts = filled
        trade.avg_fill_price = price if filled > 0 else None  # limit price = conservative upper bound on the true fill
        trade.fee = trade_fee(filled, price) if filled > 0 else None
        trade.order_status = "filled" if filled > 0 else "cancelled"
        db.commit()

        if filled <= 0:
            logger.info(f"LIVE order for {ticker} not filled in time -> cancelled (no cost)")
            return None
        logger.info(f"LIVE TRADE FILLED: {ticker} {side.upper()} x{filled:g} @ {price_cents}c | fair {p_side:.1%}")
        await notify("Real trade placed", f"Bought {filled:g} {side.upper()} on `{ticker}` at {price_cents}¢", BLUE, [
            ("Cost", f"${cost:.2f} incl. fee"), ("Model fair", f"{p_side:.1%}"), ("Seconds left", f"{d['seconds_remaining']:.0f}")])
        return {"ticker": ticker, "direction": side, "filled": filled, "price": price}
    finally:
        db.close()


def _summary(db) -> dict:
    allt = db.query(BtcLiveTrade).filter(BtcLiveTrade.settled == True, BtcLiveTrade.pnl.isnot(None)).all()
    return {"n": len(allt), "wins": sum(1 for t in allt if t.pnl > 0), "net": round(sum(t.pnl for t in allt), 2)}


async def report_settlements() -> list:
    """Settle finished real trades and post each result to Discord with the running total."""
    settled = await settle_live_trades()
    if not settled:
        return []
    db = SessionLocal()
    try:
        s = _summary(db)
    finally:
        db.close()
    for t in settled:
        win = t["result"] == "win"
        await notify(f"Real trade {'WON' if win else 'lost'}: ${t['pnl']:+.2f}", f"`{t['ticker']}`", GREEN if win else RED, [
            ("Running net", f"${s['net']:+.2f}"), ("Settled trades", s["n"]), ("Wins", s["wins"]),
            ("Loss limit left", f"${settings.BTC_LIVE_TOTAL_LOSS_LIMIT + min(s['net'], 0):.2f}")])
    return settled


async def daily_summary() -> None:
    db = SessionLocal()
    try:
        state = _get_or_create_state(db)
        s = _summary(db)
        since = datetime.utcnow() - timedelta(hours=24)
        day = db.query(BtcLiveTrade).filter(BtcLiveTrade.settled == True, BtcLiveTrade.entry_time >= since).all()
        day_net = round(sum((t.pnl or 0) for t in day), 2)
        status = "HALTED: " + (state.halted_reason or "") if state.halted_at else ("ON" if state.enabled else "OFF (DB switch)")
    finally:
        db.close()
    mode = "DRY-RUN (no orders)" if settings.BTC_LIVE_DRY_RUN else "REAL MONEY"
    await notify("Daily live-trading summary", f"Mode: **{mode}** | Status: **{status}**", AMBER, [
        ("Last 24h trades", len(day)), ("Last 24h net", f"${day_net:+.2f}"),
        ("All-time net", f"${s['net']:+.2f}"), ("All-time W/L", f"{s['wins']}/{s['n'] - s['wins']}")])
