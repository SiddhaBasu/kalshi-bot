"""Real-money executor: every safety rule, using fakes -- no network, no real orders."""
import asyncio
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.config import settings
from backend.models.database import Base, BtcLiveTrade, BtcLiveTradingState
from backend.core import btc_live_late_window as live


def make_db(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(live, "SessionLocal", Session)
    return Session


class FakeClient:
    def __init__(self, fill=True):
        self.placed, self.cancelled, self.fill = [], [], fill

    async def place_order(self, **kw):
        self.placed.append(kw)
        return {"order": {"order_id": "o1"}}

    async def get_order(self, oid):
        if self.fill:
            return {"order": {"status": "executed", "fill_count_fp": "1", "remaining_count_fp": "0"}}
        return {"order": {"status": "resting", "fill_count_fp": "0", "remaining_count_fp": "1"}}

    async def cancel_order(self, oid):
        self.cancelled.append(oid)


def decision(**over):
    d = {"ticker": "KXBTC15M-T1", "market": {}, "close_time": datetime.utcnow() + timedelta(seconds=40),
         "now": datetime.utcnow(), "seconds_remaining": 40.0, "strike": 45000, "spot": 45015, "known_avg": 45010,
         "n_known": 20, "sigma": 1e-4, "fair_yes": 0.80, "yes_ask": 0.70, "no_ask": 0.31, "best_side": "yes", "net_edge": 0.08}
    d.update(over)
    return d


@pytest.fixture
def rig(monkeypatch):
    Session = make_db(monkeypatch)
    client = FakeClient()
    monkeypatch.setattr(live, "_client", client)

    async def ev(): return decision()
    async def bal(): return 100.0
    async def none_existing(t): return False
    async def quiet(*a, **k): return None
    monkeypatch.setattr(live, "evaluate_late_window", ev)
    monkeypatch.setattr(live, "get_available_balance_usd", bal)
    monkeypatch.setattr(live, "_existing_order_for_ticker", none_existing)
    monkeypatch.setattr(live, "notify", quiet)
    monkeypatch.setattr(settings, "BTC_LIVE_TRADING_ENABLED", True)
    monkeypatch.setattr(settings, "BTC_LIVE_DRY_RUN", False)
    monkeypatch.setattr(settings, "BTC_LIVE_TOTAL_LOSS_LIMIT", 10.0)
    monkeypatch.setattr(settings, "BTC_LATE_MIN_NET_EDGE", 0.05)
    db = Session()
    db.add(BtcLiveTradingState(enabled=True, daily_loss_limit=20.0)); db.commit(); db.close()
    return Session, client, monkeypatch


def run(coro):
    return asyncio.run(coro)


def test_happy_path_places_exactly_one_contract(rig):
    Session, client, _ = rig
    res = run(live.generate_live_late_window_trade())
    assert res and len(client.placed) == 1
    assert client.placed[0]["count"] == 1 and client.placed[0]["price_cents"] == 70
    assert client.placed[0]["client_order_id"] == "btc15m-KXBTC15M-T1"


def test_code_switch_off_places_nothing(rig):
    _, client, mp = rig
    mp.setattr(settings, "BTC_LIVE_TRADING_ENABLED", False)
    assert run(live.generate_live_late_window_trade()) is None and not client.placed


def test_dry_run_places_nothing(rig):
    _, client, mp = rig
    mp.setattr(settings, "BTC_LIVE_DRY_RUN", True)
    assert run(live.generate_live_late_window_trade()) is None and not client.placed


def test_db_switch_off_places_nothing(rig):
    Session, client, _ = rig
    db = Session(); db.query(BtcLiveTradingState).update({"enabled": False}); db.commit(); db.close()
    assert run(live.generate_live_late_window_trade()) is None and not client.placed


def test_spend_cap_blocks_expensive_contract(rig):
    _, client, mp = rig
    async def ev(): return decision(yes_ask=0.96, fair_yes=0.999, net_edge=0.2)  # under the 97c price cap, over a 90c spend cap
    mp.setattr(live, "evaluate_late_window", ev)
    mp.setattr(settings, "BTC_LIVE_MAX_SPEND_PER_WINDOW", 0.90)
    assert run(live.generate_live_late_window_trade()) is None and not client.placed


def test_edge_gone_at_paid_price_blocks(rig):
    _, client, mp = rig
    async def ev(): return decision(fair_yes=0.72, yes_ask=0.70, net_edge=0.08)  # 2c edge < fee + margin
    mp.setattr(live, "evaluate_late_window", ev)
    assert run(live.generate_live_late_window_trade()) is None and not client.placed


def test_no_duplicate_when_trade_exists_locally(rig):
    Session, client, _ = rig
    db = Session(); db.add(BtcLiveTrade(ticker="KXBTC15M-T1", client_order_id="x")); db.commit(); db.close()
    assert run(live.generate_live_late_window_trade()) is None and not client.placed


def test_no_duplicate_when_kalshi_already_has_an_order(rig):
    _, client, mp = rig
    async def yes(t): return True
    mp.setattr(live, "_existing_order_for_ticker", yes)
    assert run(live.generate_live_late_window_trade()) is None and not client.placed


def test_total_loss_limit_halts_permanently(rig):
    Session, client, _ = rig
    db = Session()
    db.add(BtcLiveTrade(ticker="A", client_order_id="a", settled=True, pnl=-10.2, filled_contracts=1)); db.commit(); db.close()
    assert run(live.generate_live_late_window_trade()) is None and not client.placed
    db = Session(); st = db.query(BtcLiveTradingState).first(); assert st.halted_at is not None; db.close()
    assert run(live.generate_live_late_window_trade()) is None and not client.placed  # stays halted


def test_worst_case_that_would_breach_limit_skips_but_does_not_halt(rig):
    Session, client, _ = rig
    db = Session()
    db.add(BtcLiveTrade(ticker="A", client_order_id="a", settled=True, pnl=-9.4, filled_contracts=1)); db.commit(); db.close()
    assert run(live.generate_live_late_window_trade()) is None and not client.placed  # -9.4 - 0.72 < -10
    db = Session(); assert db.query(BtcLiveTradingState).first().halted_at is None; db.close()


def test_unfilled_order_is_cancelled_and_costs_nothing(rig):
    Session, client, mp = rig
    client.fill = False
    mp.setattr(settings, "BTC_LIVE_LATE_WAIT_SECONDS", 0.0)
    assert run(live.generate_live_late_window_trade()) is None
    assert client.cancelled == ["o1"]
    db = Session(); t = db.query(BtcLiveTrade).first()
    assert t.order_status == "cancelled" and not t.filled_contracts; db.close()
