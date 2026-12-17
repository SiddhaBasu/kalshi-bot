"""
Settlement-aware late-window paper strategy (simulated only -- never places a real order).

Kalshi settles KXBTC15M on the simple average of the last 60 seconds of BRTI, not on one price.
Inside the final ~75 s part of that average is already locked in, so P(YES) can be computed
almost exactly instead of guessed:

  s > 60 s left : average over [s-60, s] from now.   mean = spot,   var = sigma^2 (s-60 + 20)
  s <= 60 s left: k = 60-s seconds already known.     mean = (k*known_avg + s*spot)/60,
                                                       var = sigma^2 s^3 / (3 * 3600)
  plus an independent Coinbase-vs-BRTI basis term (BTC_LATE_BASIS_STD_BPS) so we are never
  over-confident because our price is only a proxy for the settlement index.

We buy the side whose ask is below that fair probability by more than the fee plus a margin.
Every evaluation is journaled (BtcLateWindowSignal) so the idea can be scored on all windows.
"""
import asyncio
import json
import logging
import math
from datetime import datetime, timedelta
from typing import Optional

from backend.config import settings
from backend.models.database import SessionLocal, BtcPaperTrade, BtcPaperBotState, BtcLateWindowSignal
from backend.btcmarket import candles as candles_mod
from backend.btcmarket import kalshi_poll
from backend.btcmarket import orderbook
from backend.btcmarket.fees import trade_fee
from backend.core.btc_model_training import rolling_realized_vol_per_second, VOL_WINDOW_MINUTES

logger = logging.getLogger("trading_bot")

SETTLEMENT_WINDOW_SECONDS = 60


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def settlement_yes_probability(
    strike: float, spot: float, known_avg: Optional[float], seconds_remaining: float,
    sigma_rel: float, basis_std_bps: float, staleness_seconds: float = 0.0,
) -> float:
    """P(60 s average of the price before close >= strike), driftless Brownian motion. See module docstring."""
    s = max(seconds_remaining, 0.0)
    sigma_abs = sigma_rel * spot
    if s > SETTLEMENT_WINDOW_SECONDS:
        mean = spot
        var = sigma_abs ** 2 * ((s - SETTLEMENT_WINDOW_SECONDS) + SETTLEMENT_WINDOW_SECONDS / 3.0)
    else:
        k = SETTLEMENT_WINDOW_SECONDS - s
        known = known_avg if known_avg is not None else spot
        mean = (k * known + s * spot) / SETTLEMENT_WINDOW_SECONDS
        var = sigma_abs ** 2 * s ** 3 / (3.0 * SETTLEMENT_WINDOW_SECONDS ** 2)
    var += (spot * basis_std_bps / 1e4) ** 2
    var += sigma_abs ** 2 * max(staleness_seconds, 0.0)  # our spot is this many seconds old: it may have moved since
    sd = math.sqrt(var)
    p = 1.0 - _norm_cdf((strike - mean) / sd)
    return min(max(p, 0.01), 0.99)


def _tick_stats(close_time: datetime, now: datetime):
    """(latest_price, known_avg over ticks inside the settlement minute, n_known, tick-based 1 s relative vol)."""
    ticks = list(candles_mod._TICK_BUFFER)
    if not ticks:
        return None
    spot = ticks[-1][1]
    window_start = close_time - timedelta(seconds=SETTLEMENT_WINDOW_SECONDS)
    known = [p for t, p in ticks if window_start <= t <= now]
    known_avg = sum(known) / len(known) if known else None
    rets = [math.log(ticks[i][1] / ticks[i - 1][1]) for i in range(1, len(ticks)) if ticks[i - 1][1] > 0 and ticks[i][1] > 0]
    tick_vol = None
    if len(rets) >= 30:
        mean = sum(rets) / len(rets)
        tick_vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1))
    return spot, known_avg, len(known), tick_vol


async def evaluate_late_window() -> Optional[dict]:
    """Side-effect-free decision for the current window: fair probability, asks, and the best side's edge after fee.
    Shared by the paper trader and the live (real-money) executor. Returns None when it is not time to act."""
    market = await kalshi_poll.get_current_market()
    if not market:
        return None
    ticker = market.get("ticker", "")
    strike = market.get("floor_strike")
    close_time = kalshi_poll._parse_kalshi_time(market.get("close_time"))
    if not ticker or not strike or not close_time:
        return None

    now = datetime.utcnow()
    s = (close_time - now).total_seconds()
    if s > settings.BTC_LATE_MAX_SECONDS or s < settings.BTC_LATE_MIN_SECONDS:
        return None

    stats = _tick_stats(close_time, now)
    if not stats:
        return None
    spot, known_avg, n_known, tick_vol = stats
    if (now - candles_mod._TICK_BUFFER[-1][0]).total_seconds() > settings.BTC_LATE_MAX_TICK_AGE_SECONDS:
        return None  # price feed has stalled; never act on it

    # Need the settlement minute's elapsed ticks to be mostly present, otherwise known_avg is unreliable.
    expected_known = max(SETTLEMENT_WINDOW_SECONDS - s, 0.0)
    if s <= SETTLEMENT_WINDOW_SECONDS and n_known < 0.7 * expected_known:
        return None

    await candles_mod.ensure_recent_candles(60, timedelta(minutes=VOL_WINDOW_MINUTES + 10))
    closes = [c["close"] for c in candles_mod.get_cached_candles(60, timedelta(minutes=VOL_WINDOW_MINUTES + 10))]
    sigma = rolling_realized_vol_per_second(closes) if len(closes) > 2 else None
    if sigma is None:
        return None
    sigma = max(sigma, tick_vol or 0.0)  # never trust a calm 1-minute vol over what the last 90 s of ticks show

    fair_yes = settlement_yes_probability(strike, spot, known_avg, s, sigma, settings.BTC_LATE_BASIS_STD_BPS,
                                          settings.BTC_LATE_STALENESS_SECONDS)

    try:
        ladders = await orderbook.get_ask_ladders(ticker)
    except Exception as e:
        logger.debug(f"late-window orderbook fetch failed for {ticker}: {e}")
        return None
    yes_ask = ladders["yes_asks"][0][0] if ladders["yes_asks"] else None
    no_ask = ladders["no_asks"][0][0] if ladders["no_asks"] else None

    best_side, net_edge = None, None
    options = []
    if yes_ask:
        options.append(("yes", fair_yes - yes_ask - trade_fee(1, yes_ask), yes_ask))
    if no_ask:
        options.append(("no", (1 - fair_yes) - no_ask - trade_fee(1, no_ask), no_ask))
    if options:
        best_side, net_edge, _ = max(options, key=lambda o: o[1])

    return {
        "ticker": ticker, "market": market, "close_time": close_time, "now": now, "seconds_remaining": s,
        "strike": strike, "spot": spot, "known_avg": known_avg, "n_known": n_known, "sigma": sigma,
        "fair_yes": fair_yes, "yes_ask": yes_ask, "no_ask": no_ask, "best_side": best_side, "net_edge": net_edge,
    }


async def generate_late_window_trade() -> Optional[dict]:
    d = await evaluate_late_window()
    if not d:
        return None
    ticker, market, close_time, now, s = d["ticker"], d["market"], d["close_time"], d["now"], d["seconds_remaining"]
    strike, spot, known_avg, n_known, sigma = d["strike"], d["spot"], d["known_avg"], d["n_known"], d["sigma"]
    fair_yes, yes_ask, no_ask, best_side, net_edge = d["fair_yes"], d["yes_ask"], d["no_ask"], d["best_side"], d["net_edge"]

    db = SessionLocal()
    try:
        sig = BtcLateWindowSignal(
            ticker=ticker, timestamp=now, seconds_remaining=s, strike=strike, spot=spot, known_avg=known_avg,
            sigma_rel=sigma, fair_yes=fair_yes, yes_ask=yes_ask, no_ask=no_ask, best_side=best_side,
            net_edge=net_edge, traded=False,
        )
        db.add(sig)

        trade = None
        already = db.query(BtcPaperTrade).filter(BtcPaperTrade.ticker == ticker).first()
        if (not already and best_side and net_edge is not None and net_edge >= settings.BTC_LATE_MIN_NET_EDGE):
            # Decide on what we knew, fill on the book as it is LATER: if the market repriced against us
            # during order latency, the trade is skipped (pessimistic on purpose).
            await asyncio.sleep(settings.BTC_LATE_FILL_DELAY_SECONDS)
            fill = await orderbook.get_realistic_contract_fill(ticker, best_side, 1.0)
            if fill and fill["avg_price"] is not None and fill["avg_price"] <= settings.BTC_LATE_MAX_ENTRY_PRICE:
                entry = fill["avg_price"]
                fee = trade_fee(1, entry)
                p_side = fair_yes if best_side == "yes" else 1 - fair_yes
                edge_real = p_side - entry
                from backend.core.btc_paper_trading import _loss_cap_allows
                if edge_real - fee >= settings.BTC_LATE_MIN_NET_EDGE and _loss_cap_allows(db, fill["filled_notional"] + fee):
                    state = db.query(BtcPaperBotState).first()
                    if not state:
                        state = BtcPaperBotState(bankroll=settings.BTC_PAPER_INITIAL_BANKROLL)
                        db.add(state)
                        db.flush()
                    db.add(BtcPaperTrade(
                        ticker=ticker, event_ticker=market.get("event_ticker", ""), entry_time=now, close_time=close_time,
                        direction=best_side, entry_price=entry, quoted_price=yes_ask if best_side == "yes" else no_ask,
                        size=fill["filled_notional"], model_probability=fair_yes,
                        market_probability=(yes_ask if yes_ask else 0.5), edge=edge_real, fee=fee,
                        features_json=json.dumps({"strategy": "late_window", "seconds_remaining": s, "known_avg": known_avg,
                                                  "spot": spot, "sigma_rel": sigma, "n_known_ticks": n_known}),
                    ))
                    sig.traded = True
                    trade = {"ticker": ticker, "direction": best_side, "size": round(fill["filled_notional"], 2),
                             "entry_price": round(entry, 4), "edge": round(edge_real - fee, 4)}
                    logger.info(f"PAPER LATE-WINDOW: {ticker} {best_side.upper()} @ {entry:.0%} | fair YES {fair_yes:.1%} | "
                                f"{s:.0f}s left | net edge {edge_real - fee:+.1%}")
        db.commit()
        return trade
    finally:
        db.close()


async def settle_late_window_signals() -> int:
    """Fill in the actual result on journaled signals (traded or not) once their window has closed."""
    from backend.scanner.kalshi_api import KalshiScannerAPI
    api = KalshiScannerAPI()
    db = SessionLocal()
    done = 0
    try:
        cutoff = datetime.utcnow() - timedelta(seconds=90)
        tickers = [t for (t,) in db.query(BtcLateWindowSignal.ticker)
                   .filter(BtcLateWindowSignal.result.is_(None), BtcLateWindowSignal.timestamp <= cutoff).distinct().limit(10).all()]
        for ticker in tickers:
            market = await api.get_market(ticker, use_cache=False)
            result = (market or {}).get("result", "")
            if result in ("yes", "no"):
                done += db.query(BtcLateWindowSignal).filter(BtcLateWindowSignal.ticker == ticker).update({"result": result})
        db.commit()
        return done
    finally:
        db.close()
