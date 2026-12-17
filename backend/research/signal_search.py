"""
Signal search on CAUSAL data: does anything add information beyond the market's own price?

Every candidate starts from logit(market mid) and must earn a correction on top of it.
Scored walk-forward by window; improvements are reported as a paired difference vs the market
with a window-clustered standard error, so noise isn't mistaken for signal.

    PYTHONPATH=. python -m backend.research.signal_search [lookback_days]
"""
import asyncio
import json
import os
import sys

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression

from backend.btcmarket.fees import trade_fee
from backend.config import settings
from backend.core.btc_model_training import FEATURE_COLUMNS, build_feature_frame

MIN_TRAIN, N_FOLDS = 150, 5
CACHE = os.environ.get("SIGNAL_CACHE", "/tmp/claude-0/s/523948283419/scratchpad/frame.pkl")

GROUPS = {
    "gbm_prior": ["gbm_logit"],
    "position_z": ["z_score"],
    "staleness": ["quote_age_seconds", "btc_move_since_quote"],
    "momentum": ["m1_ret_1m", "m1_ret_5m", "m1_vol_sum_5m", "m1_vol_sum_15m", "path_efficiency_15m"],
    "technicals": ["rsi_14", "macd_histogram_pct", "bollinger_pct_b", "vwap_deviation_60m"],
    "volatility": ["realized_vol_per_second", "h1_range_pct", "h1_log_return"],
    "calendar_bias": ["hour_sin", "hour_cos", "settlement_bias"],
}


def logit(p):
    p = np.clip(p, 0.01, 0.99)
    return np.log(p / (1 - p))


def prep(df):
    df = df.copy()
    df["mkt_logit"] = logit(df["yes_mid"].values)
    df["gbm_logit"] = logit(df["gbm_prob"].values)
    sigma_t = df["realized_vol_per_second"] * np.sqrt(df["seconds_remaining"])
    df["z_score"] = (df["distance_log"] / sigma_t.replace(0, np.nan)).clip(-6, 6)
    for c in ("m1_vol_sum_5m", "m1_vol_sum_15m"):
        df[c] = np.log1p(df[c])
    return df.replace([np.inf, -np.inf], np.nan).dropna(subset=FEATURE_COLUMNS + ["z_score"])


def folds(df):
    order = df.groupby("ticker")["close_time"].first().sort_values().index.tolist()
    cuts = np.linspace(MIN_TRAIN, len(order), N_FOLDS + 1).astype(int)
    for i in range(N_FOLDS):
        yield order[:cuts[i]], order[cuts[i]:cuts[i + 1]]


def fit_logistic(cols):
    def run(tr, va, te):
        X = ["mkt_logit"] + cols
        mu, sd = tr[X].mean(), tr[X].std().replace(0, 1)
        m = LogisticRegression(C=0.5, max_iter=500).fit((tr[X] - mu) / sd, tr["label"])
        return m.predict_proba((te[X] - mu) / sd)[:, 1]
    return run


def fit_residual_xgb(tr, va, te):
    """XGBoost whose starting margin IS the market, so it can only learn corrections."""
    import xgboost as xgb
    m = xgb.XGBClassifier(n_estimators=300, max_depth=2, learning_rate=0.03, subsample=0.7,
                          colsample_bytree=0.7, reg_lambda=10.0, min_child_weight=50,
                          eval_metric="logloss", early_stopping_rounds=25)
    m.fit(tr[FEATURE_COLUMNS], tr["label"], base_margin=tr["mkt_logit"],
          eval_set=[(va[FEATURE_COLUMNS], va["label"])], base_margin_eval_set=[va["mkt_logit"]], verbose=False)
    return m.predict_proba(te[FEATURE_COLUMNS], base_margin=te["mkt_logit"])[:, 1]


def walk(df, fit):
    parts = []
    for train_t, test_t in folds(df):
        cut = int(len(train_t) * 0.85)
        tr, va = df[df["ticker"].isin(train_t[:cut])], df[df["ticker"].isin(train_t[cut:])]
        te = df[df["ticker"].isin(test_t)].copy()
        te["p"] = fit(tr, va, te)
        parts.append(te)
    return pd.concat(parts)


def paired(oos, mask=None):
    """Mean Brier improvement over the market (positive = better) and its window-clustered SE."""
    o = oos if mask is None else oos[mask]
    d = (o["yes_mid"] - o["label"]) ** 2 - (o["p"] - o["label"]) ** 2
    per_win = d.groupby(o["ticker"]).mean()
    n = len(per_win)
    mean, se = float(per_win.mean()), float(per_win.std(ddof=1) / np.sqrt(n))
    return round(mean, 5), round(se, 5), round(mean / se, 2) if se else None


def backtest(oos):
    """One contract per window, first row that clears the gate, net of Kalshi fee."""
    pn = []
    for _, g in oos.sort_values("timestamp").groupby("ticker", sort=False):
        for r in g.itertuples():
            yes = r.p > r.yes_mid
            price = (r.yes_mid + r.spread / 2) if yes else 1 - (r.yes_mid - r.spread / 2)
            edge = (r.p - price) if yes else ((1 - r.p) - price)
            fee = trade_fee(1, price)
            if abs(r.p - r.yes_mid) < settings.MIN_EDGE_THRESHOLD or price > settings.MAX_ENTRY_PRICE or edge - fee < settings.BTC_PAPER_MIN_NET_EDGE:
                continue
            won = (r.label == 1) if yes else (r.label == 0)
            pn.append((1 - price if won else -price) - fee)
            break
    a = np.array(pn)
    if len(a) < 2:
        return {"trades": int(len(a))}
    se = a.std(ddof=1) / np.sqrt(len(a))
    return {"trades": int(len(a)), "win_rate": round(float((a > 0).mean()), 3),
            "avg_net": round(float(a.mean()), 4), "ci95": [round(float(a.mean() - 1.96 * se), 4), round(float(a.mean() + 1.96 * se), 4)]}


async def main(days):
    if os.path.exists(CACHE):
        df = pd.read_pickle(CACHE)
    else:
        df = await build_feature_frame(days, causal=True)
        df.to_pickle(CACHE)
    df = prep(df)
    print(f"rows={len(df)} windows={df['ticker'].nunique()}")

    candidates = {"market_only (recalibrated)": fit_logistic([])}
    for g, cols in GROUPS.items():
        candidates[f"market + {g}"] = fit_logistic(cols)
    candidates["market + ALL groups"] = fit_logistic([c for cs in GROUPS.values() for c in cs])
    candidates["residual XGBoost (23 feats)"] = fit_residual_xgb

    rows = []
    for name, fit in candidates.items():
        oos = walk(df, fit)
        all_ = paired(oos)
        early = paired(oos, oos["seconds_remaining"] >= 300)
        rows.append({"model": name, "brier_gain_all": all_, "brier_gain_5min_plus": early, "backtest": backtest(oos)})
        print(f"{name:34s} all {all_[0]:+.5f} (t={all_[2]})  5m+ {early[0]:+.5f} (t={early[2]})  {rows[-1]['backtest']}")
    with open("docs/signal_search_results.json", "w") as f:
        json.dump(rows, f, indent=2)


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 21))
