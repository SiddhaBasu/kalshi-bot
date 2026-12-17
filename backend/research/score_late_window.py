"""
Score the late-window strategy from its own journal (btc_late_window_signals) and its paper trades.

    PYTHONPATH=. python -m backend.research.score_late_window

Pass bar (fixed in advance): >= 300 traded windows AND the 95% CI of average net P&L per contract
(after Kalshi fee) entirely above zero, using the DELAYED-fill paper trades. The journal-based
"counterfactual" numbers use quoted asks with no fill delay, so they are an upper bound.
"""
import numpy as np
import pandas as pd

from backend.btcmarket.fees import trade_fee
from backend.config import settings
from backend.models.database import SessionLocal, BtcLateWindowSignal, BtcPaperTrade

MIN_TRADES = 300


def ci(a):
    a = np.asarray(a, float)
    if len(a) < 2:
        return None
    se = a.std(ddof=1) / np.sqrt(len(a))
    return round(a.mean() - 1.96 * se, 4), round(a.mean() + 1.96 * se, 4)


def main():
    db = SessionLocal()
    try:
        sig = pd.read_sql(db.query(BtcLateWindowSignal).statement, db.bind)
        trades = pd.read_sql(db.query(BtcPaperTrade).statement, db.bind)
    finally:
        db.close()

    print(f"journal rows: {len(sig)}  windows seen: {sig['ticker'].nunique() if len(sig) else 0}")
    done = sig.dropna(subset=["result"]).copy()
    print(f"windows with a settled result: {done['ticker'].nunique() if len(done) else 0}")
    if done.empty:
        print("Nothing settled yet -- keep collecting.")
        return

    done["yes_won"] = (done["result"] == "yes").astype(int)
    # market-implied P(yes) from the book (needs both sides listed)
    both = done.dropna(subset=["yes_ask", "no_ask"]).copy()
    both["mkt"] = (both["yes_ask"] + (1 - both["no_ask"])) / 2

    near60 = done[(done["seconds_remaining"] <= 65) & (done["seconds_remaining"] >= 55)].drop_duplicates("ticker")
    if len(near60):
        fav = np.maximum(near60["fair_yes"], 1 - near60["fair_yes"])
        print(f"at ~60 s left: {len(near60)} windows, model favourite >= 99% in {(fav >= .99).mean():.0%}, "
              f"fair>=95% in {(fav >= .95).mean():.0%}")
    if len(both):
        b_model = ((both["fair_yes"] - both["yes_won"]) ** 2).mean()
        b_mkt = ((both["mkt"] - both["yes_won"]) ** 2).mean()
        print(f"Brier on rows with both sides listed (n={len(both)}): model {b_model:.5f} vs market {b_mkt:.5f}")

    # counterfactual: first qualifying row per window at the quoted ask, no fill delay
    pnl = []
    for _, g in done.sort_values("timestamp").groupby("ticker"):
        q = g[(g["net_edge"] >= settings.BTC_LATE_MIN_NET_EDGE) & g["best_side"].notna()]
        if q.empty:
            continue
        r = q.iloc[0]
        price = r["yes_ask"] if r["best_side"] == "yes" else r["no_ask"]
        if not price or price > settings.BTC_LATE_MAX_ENTRY_PRICE:
            continue
        won = (r["yes_won"] == 1) if r["best_side"] == "yes" else (r["yes_won"] == 0)
        pnl.append((1 - price if won else -price) - trade_fee(1, price))
    print(f"\ncounterfactual (quoted ask, NO fill delay -> upper bound): {len(pnl)} trades"
          + (f", avg net {np.mean(pnl):+.4f}/contract, 95% CI {ci(pnl)}" if len(pnl) > 1 else ""))

    t = trades[trades["settled"] == True] if len(trades) else trades
    if len(t) and "features_json" in t:
        t = t[t["features_json"].fillna("").str.contains("late_window")]
    if len(t):
        net = t["pnl"].astype(float)
        print(f"actual paper trades (delayed fills, loss cap): {len(t)}, win rate {(net > 0).mean():.0%}, "
              f"avg net {net.mean():+.4f}, total ${net.sum():+.2f}, 95% CI {ci(net)}")
        lo = ci(net)
        verdict = "PASS" if len(t) >= MIN_TRADES and lo and lo[0] > 0 else "NOT PROVEN"
        print(f"\nVERDICT vs pre-set bar (>= {MIN_TRADES} trades, CI above 0): {verdict}")
    else:
        print("\nno settled late-window paper trades yet")
        print(f"VERDICT vs pre-set bar (>= {MIN_TRADES} trades, CI above 0): NOT PROVEN (no trades)")


if __name__ == "__main__":
    main()
