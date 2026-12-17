"""
Where is Kalshi's price wrong? No model: for each time-left slice (one row per window, so rows
are independent), bucket by market price and compare realized YES frequency to the price,
plus the net-of-fee P&L of simply buying either side at the quoted ask.

    PYTHONPATH=. python -m backend.research.mispricing_map
"""
import json
import os

import numpy as np
import pandas as pd

from backend.btcmarket.fees import trade_fee

CACHE = os.environ.get("SIGNAL_CACHE", "/tmp/claude-0/s/523948283419/scratchpad/frame.pkl")
BINS = [0, .1, .2, .3, .4, .5, .6, .7, .8, .9, 1.0]


def main():
    df = pd.read_pickle(CACHE)
    df["secs"] = df["seconds_remaining"].round().astype(int)
    df["bucket"] = pd.cut(df["yes_mid"], BINS, include_lowest=True)
    df["yes_ask"] = df["yes_mid"] + df["spread"] / 2
    df["no_ask"] = 1 - (df["yes_mid"] - df["spread"] / 2)
    df["pnl_yes"] = np.where(df["label"] == 1, 1 - df["yes_ask"], -df["yes_ask"]) - df["yes_ask"].map(lambda p: trade_fee(1, p) if 0 < p < 1 else 0)
    df["pnl_no"] = np.where(df["label"] == 0, 1 - df["no_ask"], -df["no_ask"]) - df["no_ask"].map(lambda p: trade_fee(1, p) if 0 < p < 1 else 0)

    cells = []
    for secs, g in df.groupby("secs"):
        if secs % 60 or secs < 60 or secs > 840:
            continue
        for b, c in g.groupby("bucket", observed=True):
            n = len(c)
            if n < 40:
                continue
            p, f = c["yes_mid"].mean(), c["label"].mean()
            se = np.sqrt(max(p * (1 - p), 1e-4) / n)
            cells.append({"secs_left": int(secs), "price": str(b), "n": n, "mkt": round(p, 3), "freq": round(f, 3),
                          "gap": round(f - p, 3), "t": round((f - p) / se, 2),
                          "net_buy_yes": round(c["pnl_yes"].mean(), 3), "net_buy_no": round(c["pnl_no"].mean(), 3)})
    cells = pd.DataFrame(cells)
    print(f"cells tested: {len(cells)}  (expect ~{0.012*len(cells):.1f} with |t|>2.5 by chance; Bonferroni bar ~|t|>3.6)\n")
    print("Pooled calibration by price bucket (all times, one row/window/minute -> SE overstated; indicative only)")
    pooled = df.groupby("bucket", observed=True).agg(n=("label", "size"), mkt=("yes_mid", "mean"), freq=("label", "mean"),
                                                      net_buy_yes=("pnl_yes", "mean"), net_buy_no=("pnl_no", "mean")).round(3)
    pooled["gap"] = (pooled["freq"] - pooled["mkt"]).round(3)
    print(pooled.to_string(), "\n")
    print("Cells with |t| >= 2.5:")
    print(cells[cells["t"].abs() >= 2.5].sort_values("t", key=abs, ascending=False).head(15).to_string(index=False))
    best = max(cells["net_buy_yes"].max(), cells["net_buy_no"].max())
    print(f"\nBest raw net-of-fee average over any cell (n>=40, before multiple-testing): {best:+.3f} per contract")
    cells.to_json("docs/mispricing_map_cells.json", orient="records", indent=1)


if __name__ == "__main__":
    main()
