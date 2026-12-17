"""Backtest of the desk's MECHANICAL rules only (levels, reward:risk gate, stops, targets).

The AI debate is not backtested: past news/sentiment are unavailable and the models already
know how history turned out, so any result would be contaminated. Judge that layer forward, on paper.

Assumptions: signal at the close, fill at the next open, stop at 1.5 ATR, target = 20-day high/low capped at 3R,
reward:risk >= 1.5, one trade per ticker at a time, 20-day time exit, 0.1R cost per trade, and a day that
touches both stop and target counts as a loss.
"""
import sys
import numpy as np
import pandas as pd
import yfinance as yf

from desk.data import WATCHLIST
from desk.orders import STOP_ATR, MAX_RR, MIN_RR

HOLD = 20
COST_R = 0.1


def prep(t: str) -> pd.DataFrame:
    df = yf.Ticker(t).history(period="5y", interval="1d", auto_adjust=True).dropna(subset=["Open", "High", "Low", "Close"])
    c, h, l = df["Close"], df["High"], df["Low"]
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    df["atr"] = tr.rolling(14).mean()
    df["hi20"], df["lo20"] = h.rolling(20).max(), l.rolling(20).min()
    df["sma20"], df["sma50"] = c.rolling(20).mean(), c.rolling(50).mean()
    df["relvol"] = df["Volume"] / df["Volume"].rolling(20).mean().shift()
    return df.dropna()


def levels(side, last, atr, hi, lo):
    risk = STOP_ATR * atr
    if side == "long":
        stop = last - risk
        tgt = hi if hi > last else last + 2 * risk
        tgt = min(tgt, last + MAX_RR * risk)
        return stop, tgt, (tgt - last) / risk
    stop = last + risk
    tgt = lo if lo < last else last - 2 * risk
    tgt = max(tgt, last - MAX_RR * risk)
    return stop, tgt, (last - tgt) / risk


def run(df, side, filt):
    trades, i, n = [], 0, len(df)
    a = df.to_dict("list")
    while i < n - 2:
        last, atr = a["Close"][i], a["atr"][i]
        row = {k: a[k][i] for k in ("sma20", "sma50", "relvol")} | {"close": last}
        if atr <= 0 or not filt(row, side):
            i += 1; continue
        stop, tgt, rr = levels(side, last, atr, a["hi20"][i], a["lo20"][i])
        if rr < MIN_RR:
            i += 1; continue
        entry = a["Open"][i + 1]
        sgn = 1 if side == "long" else -1
        if sgn * (entry - stop) <= 0 or sgn * (tgt - entry) <= 0:
            i += 1; continue
        risk = sgn * (entry - stop)
        r, exit_j = None, min(i + HOLD, n - 1)
        for j in range(i + 1, exit_j + 1):
            hit_stop = a["Low"][j] <= stop if side == "long" else a["High"][j] >= stop
            hit_tgt = a["High"][j] >= tgt if side == "long" else a["Low"][j] <= tgt
            if hit_stop:
                r, exit_j = -1.0, j; break
            if hit_tgt:
                r, exit_j = sgn * (tgt - entry) / risk, j; break
        if r is None:
            r = sgn * (a["Close"][exit_j] - entry) / risk
        trades.append({"date": df.index[i + 1], "r": r - COST_R})
        i = exit_j + 1
    return trades


FILTERS = {
    "long  | every setup": ("long", lambda r, s: True),
    "long  | uptrend (close>SMA50, SMA20>SMA50)": ("long", lambda r, s: r["close"] > r["sma50"] and r["sma20"] > r["sma50"]),
    "long  | uptrend + volume 1.5x": ("long", lambda r, s: r["close"] > r["sma50"] and r["sma20"] > r["sma50"] and r["relvol"] >= 1.5),
    "short | every setup": ("short", lambda r, s: True),
    "short | downtrend (close<SMA50, SMA20<SMA50)": ("short", lambda r, s: r["close"] < r["sma50"] and r["sma20"] < r["sma50"]),
    "short | downtrend + volume 1.5x": ("short", lambda r, s: r["close"] < r["sma50"] and r["sma20"] < r["sma50"] and r["relvol"] >= 1.5),
}


def stats(tr):
    if not tr:
        return "no trades"
    r = np.array([t["r"] for t in tr]); eq = r.cumsum()
    dd = (np.maximum.accumulate(eq) - eq).max()
    w, l = r[r > 0].sum(), -r[r < 0].sum()
    return f"n={len(r):4d}  win={100 * (r > 0).mean():4.1f}%  avgR={r.mean():+.2f}  totalR={r.sum():+7.1f}  PF={w / l if l else float('inf'):.2f}  maxDD={dd:.1f}R"


if __name__ == "__main__":
    data = {}
    for t in WATCHLIST:
        try: data[t] = prep(t)
        except Exception as e: print("skip", t, e, file=sys.stderr)
    print(f"{len(data)} tickers, {min(len(d) for d in data.values())}+ daily bars each\n")
    for name, (side, f) in FILTERS.items():
        allt = []
        for t, df in data.items():
            allt += [dict(x, t=t) for x in run(df, side, f)]
        print(f"{name:48s} {stats(allt)}")
        if "volume" not in name and "every" not in name:
            by = pd.DataFrame(allt)
            if len(by):
                yr = by.groupby(pd.to_datetime(by["date"], utc=True).dt.year)["r"].agg(["count", "mean"]).round(2)
                print("     by year (n, avgR):", "; ".join(f"{y}: {int(c)}, {m:+.2f}" for y, (c, m) in yr.iterrows()))
