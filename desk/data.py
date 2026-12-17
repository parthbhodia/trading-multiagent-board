"""Market data, news and crowd sentiment. Every number the bots quote comes from here."""
import hashlib
import os
import random
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pandas as pd

MOCK = os.getenv("DESK_MOCK") == "1"
NY = ZoneInfo("America/New_York")
WATCHLIST = [
    t.strip().upper()
    for t in os.getenv(
        "DESK_WATCHLIST", "NVDA,PLTR,AMD,TSLA,CRWV,NBIS,RKLB,IONQ,ASTS,BTC-USD,ETH-USD,SOL-USD"
    ).split(",")
    if t.strip()
]


def _mock_history(ticker: str) -> pd.DataFrame:
    rng = random.Random(int(hashlib.md5(ticker.encode()).hexdigest(), 16))
    price, rows = rng.uniform(20, 300), []
    for i in range(120):
        opened = price
        price *= 1 + rng.gauss(0.001, 0.025)
        hi = max(opened, price) * (1 + rng.uniform(0, 0.02))
        lo = min(opened, price) * (1 - rng.uniform(0, 0.02))
        vol = rng.uniform(5e6, 2e7) * (rng.uniform(1.5, 4) if i == 119 else 1)
        rows.append({"Open": opened, "High": hi, "Low": lo, "Close": price, "Volume": vol})
    return pd.DataFrame(rows)


_CACHE: dict = {}
CACHE_SECONDS = 300


def _history(ticker: str) -> pd.DataFrame:
    """Daily history, cached for a few minutes so one debate asks Yahoo once per ticker."""
    hit = _CACHE.get(ticker)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1].copy()
    df = _download(ticker)
    _CACHE[ticker] = (time.time(), df)
    return df.copy()


def _download(ticker: str) -> pd.DataFrame:
    if MOCK:
        return _mock_history(ticker)
    import yfinance as yf

    df = yf.Ticker(ticker).history(period="6mo", interval="1d", auto_adjust=True)
    # Yahoo sometimes returns today's row with volume but no prices yet; drop it.
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    if len(df) < 60:
        raise ValueError(f"Not enough price history for {ticker}")
    return df


def _split_live(df: pd.DataFrame, ticker: str):
    """Return (completed bars, live price). Today's bar is dropped while its session is still open,
    because a partial day's volume compared with full-day averages always looks tiny."""
    live = float(df["Close"].iloc[-1])
    if MOCK or not hasattr(df.index[-1], "strftime"):
        return df, live
    try:
        import yfinance as yf

        quote = float(yf.Ticker(ticker).fast_info["last_price"])
        if quote == quote and quote > 0:  # not NaN
            live = quote
    except Exception:
        pass
    last_day = df.index[-1].strftime("%Y-%m-%d")
    if ticker.endswith("-USD"):  # crypto: bars are UTC days and never close early
        partial = last_day >= datetime.now(timezone.utc).strftime("%Y-%m-%d")
    else:
        now = datetime.now(NY)
        partial = last_day == now.strftime("%Y-%m-%d") and now.hour < 16
    return (df.iloc[:-1], live) if partial else (df, live)


def snapshot(ticker: str) -> dict:
    """Daily-bar indicators for one ticker. Volume and indicators use completed sessions only."""
    df, live = _split_live(_history(ticker), ticker)
    close, high, low, vol = df["Close"], df["High"], df["Low"], df["Volume"]
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rsi = 100 - 100 / (1 + gain / loss.replace(0, 1e-9))
    session = df.index[-1].strftime("%Y-%m-%d") if hasattr(df.index[-1], "strftime") else "mock"
    return {
        "ticker": ticker,
        "last": round(live, 2),
        "volume_session": session,  # the completed session rel_volume refers to
        "rel_volume": round(float(vol.iloc[-1] / vol.iloc[-21:-1].mean()), 2),
        "session_change_pct": round(float(close.iloc[-1] / close.iloc[-2] - 1) * 100, 2),
        "sma20": round(float(close.rolling(20).mean().iloc[-1]), 2),
        "sma50": round(float(close.rolling(50).mean().iloc[-1]), 2),
        "rsi14": round(float(rsi.iloc[-1]), 1),
        "atr14": round(float(tr.rolling(14).mean().iloc[-1]), 2),
        "high20": round(float(high.iloc[-20:].max()), 2),
        "low20": round(float(low.iloc[-20:].min()), 2),
        "uptrend": bool(live > close.rolling(50).mean().iloc[-1] and close.rolling(20).mean().iloc[-1] > close.rolling(50).mean().iloc[-1]),
    }


def chart_bars(ticker: str, n: int = 60) -> list[dict]:
    """Last `n` completed daily candles for the result chart."""
    df, _ = _split_live(_history(ticker), ticker)
    df = df.iloc[-n:]
    if hasattr(df.index[-1], "strftime"):
        dates = [i.strftime("%Y-%m-%d") for i in df.index]
    else:  # mock data has no calendar; count back from today
        today = datetime.now(timezone.utc).date()
        dates = [(today - timedelta(days=len(df) - k)).isoformat() for k in range(len(df))]
    return [
        {"d": d, "o": round(float(r.Open), 2), "h": round(float(r.High), 2),
         "l": round(float(r.Low), 2), "c": round(float(r.Close), 2)}
        for d, r in zip(dates, df.itertuples())
    ]


def bars_since(ticker: str, date: str) -> list[dict]:
    """Daily highs/lows strictly after `date` (YYYY-MM-DD). Used to settle paper trades."""
    if MOCK:
        return []
    import yfinance as yf

    df = yf.Ticker(ticker).history(start=date, interval="1d", auto_adjust=True)
    return [
        {"date": idx.strftime("%Y-%m-%d"), "high": float(r["High"]), "low": float(r["Low"]), "close": float(r["Close"])}
        for idx, r in df.dropna(subset=["High", "Low"]).iterrows()
        if idx.strftime("%Y-%m-%d") > date
    ]


def scan(tickers=None) -> list[dict]:
    """Scout's scan: watchlist ranked by relative volume."""
    out = []
    for t in tickers or WATCHLIST:
        try:
            out.append(snapshot(t))
        except Exception as exc:
            print(f"[scout] {t}: no data ({type(exc).__name__}: {exc})", flush=True)
    # uptrends first (the desk only buys them), then by relative volume
    return sorted(out, key=lambda s: (s["uptrend"], s["rel_volume"]), reverse=True)


def headlines(ticker: str, limit: int = 6) -> list[str]:
    if MOCK:
        return [f"{ticker} shares active on heavy volume", f"Analyst reiterates rating on {ticker}"]
    try:
        import yfinance as yf

        items = yf.Ticker(ticker).news or []
    except Exception:
        return []
    titles = []
    for it in items[:limit]:
        content = it.get("content") if isinstance(it.get("content"), dict) else it
        title = content.get("title")
        if title:
            titles.append(title)
    return titles


def crowd(ticker: str) -> dict | None:
    """Bullish/bearish tag counts from recent Stocktwits posts. None if unavailable."""
    if MOCK:
        return {"bullish": 14, "bearish": 5, "untagged": 11, "source": "mock"}
    symbol = ticker.replace("-USD", ".X")  # Stocktwits crypto symbols look like BTC.X
    try:
        r = httpx.get(
            f"https://api.stocktwits.com/api/2/streams/symbol/{symbol}.json",
            timeout=8,
            headers={"User-Agent": "trading-desk/0.1"},
        )
        r.raise_for_status()
        msgs = r.json().get("messages", [])
    except Exception:
        return None
    tags = [((m.get("entities") or {}).get("sentiment") or {}).get("basic") for m in msgs]
    return {
        "bullish": tags.count("Bullish"),
        "bearish": tags.count("Bearish"),
        "untagged": tags.count(None),
        "source": "stocktwits",
    }
