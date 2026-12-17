"""Fixed-contract paper mode: exact one-contract fills and the cumulative loss cap."""
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.config import settings
from backend.models.database import Base, BtcPaperTrade
from backend.btcmarket.orderbook import simulate_contract_fill
from backend.core.btc_paper_trading import _loss_cap_allows


def _db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _trade(db, n, size, fee, settled, pnl=None):
    db.add(BtcPaperTrade(
        ticker=f"T{n}", direction="yes", entry_price=size, size=size, fee=fee,
        entry_time=datetime.utcnow(), settled=settled, pnl=pnl,
    ))
    db.commit()


def test_one_contract_fill_walks_the_book():
    assert simulate_contract_fill([(0.40, 5)], 1)["avg_price"] == 0.40
    f = simulate_contract_fill([(0.40, 0.5), (0.50, 5)], 1)
    assert abs(f["avg_price"] - 0.45) < 1e-9 and abs(f["filled_notional"] - 0.45) < 1e-9


def test_one_contract_fill_refuses_thin_book():
    assert simulate_contract_fill([(0.40, 0.5)], 1) is None
    assert simulate_contract_fill([], 1) is None


def test_loss_cap_blocks_when_worst_case_exceeds_cap(monkeypatch):
    monkeypatch.setattr(settings, "BTC_PAPER_SESSION_LOSS_CAP", 3.0)
    db = _db()
    assert _loss_cap_allows(db, 0.62)                    # empty day: fine
    _trade(db, 1, 0.60, 0.02, True, -0.62)
    _trade(db, 2, 0.60, 0.02, True, -0.62)
    _trade(db, 3, 0.60, 0.02, True, -0.62)
    _trade(db, 4, 0.60, 0.02, True, -0.62)               # realized -2.48
    assert _loss_cap_allows(db, 0.50)                    # worst case -2.98: still ok
    assert not _loss_cap_allows(db, 0.60)                # worst case -3.08: blocked


def test_open_trade_risk_counts_and_wins_offset(monkeypatch):
    monkeypatch.setattr(settings, "BTC_PAPER_SESSION_LOSS_CAP", 3.0)
    db = _db()
    _trade(db, 1, 0.60, 0.02, True, -2.40)
    _trade(db, 2, 0.60, 0.02, False)                     # open: risks 0.62
    assert not _loss_cap_allows(db, 0.20)                # -2.40 -0.62 -0.20 = -3.22
    _trade(db, 3, 0.40, 0.02, True, 1.50)                # a win offsets the day's net
    assert _loss_cap_allows(db, 0.20)                    # -0.90 -0.62 -0.20 = -1.72
