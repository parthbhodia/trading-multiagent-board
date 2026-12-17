"""Variant sweep for LONG setups with a train/test split, to avoid fitting noise.
Train = signals before 2024-01-01, test = 2024 onward. Fixed-R targets, next-open fill, 0.1R cost, 1 trade/ticker at a time."""
import itertools, numpy as np, pandas as pd
from backtest import prep, COST_R
from desk.data import WATCHLIST

SPLIT = pd.Timestamp("2024-01-01", tz="America/New_York")

FILT = {
    "none": lambda r: True,
    "uptrend": lambda r: r["close"] > r["sma50"] and r["sma20"] > r["sma50"],
    "uptrend pullback": lambda r: r["close"] > r["sma50"] and r["sma20"] > r["sma50"] and r["close"] < r["sma20"],
}

def run(df, filt, stop_atr, tgt_r, hold):
    a = df.to_dict("list"); n = len(df); out = []; i = 0
    while i < n - 2:
        last, atr = a["Close"][i], a["atr"][i]
        r_ = {"close": last, "sma20": a["sma20"][i], "sma50": a["sma50"][i]}
        if atr <= 0 or not filt(r_): i += 1; continue
        entry = a["Open"][i + 1]; stop = last - stop_atr * atr; risk = entry - stop
        if risk <= 0: i += 1; continue
        tgt = entry + tgt_r * risk; res = None; ej = min(i + hold, n - 1)
        for j in range(i + 1, ej + 1):
            if a["Low"][j] <= stop: res, ej = -1.0, j; break
            if a["High"][j] >= tgt: res, ej = tgt_r, j; break
        if res is None: res = (a["Close"][ej] - entry) / risk
        out.append((df.index[i + 1], res - COST_R)); i = ej + 1
    return out

def st(rs):
    r = np.array(rs)
    return (len(r), 100 * (r > 0).mean(), r.mean()) if len(r) else (0, 0, 0)

if __name__ == "__main__":
    data = {}
    for t in WATCHLIST:
        try: data[t] = prep(t)
        except Exception: pass
    rows = []
    for fn, s, tr, h in itertools.product(FILT, (1.5, 2, 3), (1, 1.5, 2, 3), (10, 20, 40)):
        tt = [x for df in data.values() for x in run(df, FILT[fn], s, tr, h)]
        a = [r for d, r in tt if d < SPLIT]; b = [r for d, r in tt if d >= SPLIT]
        rows.append((fn, s, tr, h, *st(a), *st(b)))
    df = pd.DataFrame(rows, columns=["filter", "stopATR", "targetR", "hold", "trN", "trWin", "trAvgR", "teN", "teWin", "teAvgR"]).round(2)
    print("Top 8 by TRAIN avg R (min 60 train trades) and how they did on TEST:")
    print(df[df.trN >= 60].sort_values("trAvgR", ascending=False).head(8).to_string(index=False))
    print("\nHow many of all", len(df), "variants are positive: train", int((df.trAvgR > 0).sum()), "| test", int((df.teAvgR > 0).sum()), "| both", int(((df.trAvgR > 0) & (df.teAvgR > 0)).sum()))
    print("Best 5 by TEST avg R (for reference only, min 60 test trades):")
    print(df[df.teN >= 60].sort_values("teAvgR", ascending=False).head(5).to_string(index=False))
