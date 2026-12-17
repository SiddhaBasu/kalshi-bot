"""
Leakage audit: does the walk-forward edge survive when every feature is causal?

Builds the training frame twice -- legacy (lookahead) and causal -- runs the same
expanding-window walk-forward XGBoost on each, and reports Brier vs the market plus a
one-contract-per-window, net-of-fee backtest. Read-only: writes no model artifacts.

    PYTHONPATH=. python -m backend.research.leakage_audit [lookback_days]
"""
import asyncio
import json
import sys

import numpy as np
import pandas as pd

from backend.btcmarket.fees import trade_fee
from backend.config import settings
from backend.core.btc_model_training import (
    FEATURE_COLUMNS, _brier, _fit_xgb, build_feature_frame,
)

MIN_TRAIN_WINDOWS = 150
N_FOLDS = 5


def walk_forward(df: pd.DataFrame) -> pd.DataFrame:
    """Out-of-fold predictions for every row, folds split by WINDOW in close-time order."""
    order = df.groupby("ticker")["close_time"].first().sort_values().index.tolist()
    cuts = np.linspace(MIN_TRAIN_WINDOWS, len(order), N_FOLDS + 1).astype(int)
    parts = []
    for i in range(N_FOLDS):
        train_t, test_t = order[:cuts[i]], order[cuts[i]:cuts[i + 1]]
        val_cut = int(len(train_t) * 0.85)
        tr = df[df["ticker"].isin(train_t[:val_cut])]
        va = df[df["ticker"].isin(train_t[val_cut:])]
        te = df[df["ticker"].isin(test_t)].copy()
        model = _fit_xgb(tr[FEATURE_COLUMNS].values, tr["label"].values,
                         va[FEATURE_COLUMNS].values, va["label"].values)
        te["xgb_prob"] = model.predict_proba(te[FEATURE_COLUMNS].values)[:, 1]
        te["fold"] = i + 1
        parts.append(te)
    return pd.concat(parts)


def brier_report(oos: pd.DataFrame) -> dict:
    y = oos["label"].values

    def block(mask):
        m = oos[mask]
        yy = m["label"].values
        return {"rows": int(len(m)),
                "xgb": round(_brier(m["xgb_prob"].values, yy), 5),
                "gbm": round(_brier(m["gbm_prob"].values, yy), 5),
                "market": round(_brier(m["yes_mid"].values, yy), 5)}

    out = {"all_rows": block(np.ones(len(oos), bool)),
           "decision_rows_300s_plus_left": block(oos["seconds_remaining"] >= 300).copy(),
           "last_60s": block(oos["seconds_remaining"] <= 60)}
    edge = (oos["xgb_prob"] - oos["yes_mid"]).abs()
    big = oos[edge >= 0.20]
    out["edge_ge_20pct"] = {
        "rows": int(len(big)),
        "model_acc": round(float(((big["xgb_prob"] >= .5).astype(int) == big["label"]).mean()), 4) if len(big) else None,
        "market_acc": round(float(((big["yes_mid"] >= .5).astype(int) == big["label"]).mean()), 4) if len(big) else None,
    }
    return out


def one_contract_backtest(oos: pd.DataFrame) -> dict:
    """First qualifying row per window; buy 1 contract at the quoted ask; pay Kalshi's fee."""
    min_edge, min_net = settings.MIN_EDGE_THRESHOLD, settings.BTC_PAPER_MIN_NET_EDGE
    pnls = []
    for _, g in oos.sort_values("timestamp").groupby("ticker", sort=False):
        for r in g.itertuples():
            yes = r.xgb_prob > r.yes_mid
            edge = abs(r.xgb_prob - r.yes_mid)
            price = (r.yes_mid + r.spread / 2) if yes else 1.0 - (r.yes_mid - r.spread / 2)  # quoted ask of the side bought
            if edge < min_edge or price <= 0 or price > settings.MAX_ENTRY_PRICE:
                continue
            fee = trade_fee(1, price)
            if (r.xgb_prob - price if yes else (1 - r.xgb_prob) - price) - fee < min_net:
                continue
            won = (r.label == 1) if yes else (r.label == 0)
            pnls.append((1.0 - price if won else -price) - fee)
            break
    a = np.array(pnls)
    if not len(a):
        return {"trades": 0}
    se = a.std(ddof=1) / np.sqrt(len(a)) if len(a) > 1 else float("nan")
    return {"trades": int(len(a)), "win_rate": round(float((a > 0).mean()), 4),
            "avg_net_pnl_per_contract": round(float(a.mean()), 4),
            "ci95": [round(float(a.mean() - 1.96 * se), 4), round(float(a.mean() + 1.96 * se), 4)],
            "total_net_pnl": round(float(a.sum()), 2)}


async def main(days: int):
    results = {}
    for name, causal in (("legacy_lookahead", False), ("causal", True)):
        df = await build_feature_frame(days, causal=causal)
        oos = walk_forward(df)
        results[name] = {"windows": int(df["ticker"].nunique()),
                         "brier": brier_report(oos),
                         "one_contract_backtest": one_contract_backtest(oos)}
    print(json.dumps(results, indent=2))
    with open("docs/leakage_audit_results.json", "w") as f:
        json.dump(results, f, indent=2)


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 60))
