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


_CAT = {}   # ticker -> (fetched_at, facts)
_MKT = {"at": 0.0, "v": None}


def catalysts(ticker: str) -> dict:
    """Checkable facts that could justify buying a beaten-down name. Stocks only; crypto has none of this.
    Every field is None when Yahoo has nothing, and nothing here is guessed."""
    import time

    if MOCK:
        return {"earnings_in_days": 40, "insider_buys": 3, "upgrades_14d": 2, "downgrades_14d": 0,
                "short_pct_float": 4.1, "target_upside_pct": 22.0}
    hit = _CAT.get(ticker)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    out = {"earnings_in_days": None, "insider_buys": None, "upgrades_14d": None, "downgrades_14d": None, "analyst_last_action_days": None,
           "short_pct_float": None, "target_upside_pct": None}
    if ticker.endswith("-USD"):
        _CAT[ticker] = (time.time(), out)
        return out
    import yfinance as yf

    tk = yf.Ticker(ticker)
    now = pd.Timestamp.now(tz="UTC").tz_localize(None)
    try:
        d = tk.calendar.get("Earnings Date") or []
        if d:
            out["earnings_in_days"] = (pd.Timestamp(d[0]) - now.normalize()).days
    except Exception:
        pass
    try:
        ins = tk.insider_transactions
        when = pd.to_datetime(ins["Start Date"], errors="coerce")
        recent = ins[when >= now - pd.Timedelta(days=60)]
        text = (recent["Text"].fillna("") + " " + recent["Transaction"].fillna("")).str.lower()
        buys = recent[text.str.contains("purchase|buy") & ~text.str.contains("sale|sell")]
        out["insider_buys"] = int(buys["Insider"].nunique())
    except Exception:
        pass
    try:
        ud = tk.upgrades_downgrades
        when = pd.to_datetime(ud.index).tz_localize(None)
        out["analyst_last_action_days"] = int((now.normalize() - when.max().normalize()).days)
        # Yahoo's analyst feed often lags by weeks. Silence in the feed is "unknown", never "zero".
        if out["analyst_last_action_days"] <= 21:
            ud = ud[when >= now - pd.Timedelta(days=14)]
            out["upgrades_14d"] = int((ud["Action"] == "up").sum())
            out["downgrades_14d"] = int((ud["Action"] == "down").sum())
    except Exception:
        pass
    try:
        info = tk.info
        if info.get("shortPercentOfFloat") is not None:
            out["short_pct_float"] = round(float(info["shortPercentOfFloat"]) * 100, 1)
        if info.get("targetMeanPrice") and info.get("currentPrice"):
            out["target_upside_pct"] = round((float(info["targetMeanPrice"]) / float(info["currentPrice"]) - 1) * 100, 1)
    except Exception:
        pass
    _CAT[ticker] = (time.time(), out)
    return out


def market_context() -> dict:
    """Is it the stock or the whole market? SPY trend and VIX. freefall blocks the catalyst lane."""
    import time

    if MOCK:
        return {"spy_vs_sma50_pct": 2.1, "spy_5d_pct": 0.8, "vix": 16.0, "freefall": False}
    if time.time() - _MKT["at"] < 600 and _MKT["v"]:
        return _MKT["v"]
    import yfinance as yf

    spy = yf.Ticker("SPY").history(period="4mo", interval="1d", auto_adjust=True)["Close"].dropna()
    vix = float(yf.Ticker("^VIX").history(period="5d", interval="1d")["Close"].dropna().iloc[-1])
    v = {
        "spy_vs_sma50_pct": round(float(spy.iloc[-1] / spy.rolling(50).mean().iloc[-1] - 1) * 100, 1),
        "spy_5d_pct": round(float(spy.iloc[-1] / spy.iloc[-6] - 1) * 100, 1),
        "vix": round(vix, 1),
    }
    v["freefall"] = bool(v["vix"] > 30 or v["spy_5d_pct"] <= -4)
    _MKT.update(at=time.time(), v=v)
    return v


def qualifying_catalysts(c: dict) -> list[str]:
    """The only things that open the catalyst lane. Everything else is context, not a reason to buy."""
    out = []
    if (c.get("insider_buys") or 0) >= 2:
        out.append(f"{c['insider_buys']} different insiders bought stock in the last 60 days")
    if (c.get("upgrades_14d") or 0) >= 2 and (c["upgrades_14d"] > (c.get("downgrades_14d") or 0)):
        out.append(f"{c['upgrades_14d']} analyst upgrades in 14 days vs {c.get('downgrades_14d') or 0} downgrades")
    return out


def describe_facts(c: dict, m: dict) -> list[str]:
    f = []
    if c.get("earnings_in_days") is not None:
        f.append(f"Earnings in {c['earnings_in_days']} days" + (" (event risk: a gap can jump the stop)" if 0 <= c["earnings_in_days"] <= 3 else ""))
    if c.get("insider_buys") is not None:
        f.append(f"Insider buyers, 60 days: {c['insider_buys']}")
    if c.get("upgrades_14d") is not None:
        f.append(f"Analysts, 14 days: {c['upgrades_14d']} up, {c.get('downgrades_14d') or 0} down")
    elif c.get("analyst_last_action_days") is not None:
        f.append(f"Analyst rating changes: UNKNOWN (the data feed's latest entry is {c['analyst_last_action_days']} days old, so it may be lagging)")
    if c.get("short_pct_float") is not None:
        f.append(f"Short interest: {c['short_pct_float']}% of float")
    if c.get("target_upside_pct") is not None:
        f.append(f"Average analyst target: {c['target_upside_pct']:+}% from here")
    f.append(f"Market: SPY {m['spy_5d_pct']:+}% over 5 days, {m['spy_vs_sma50_pct']:+}% vs its 50-day, VIX {m['vix']}" + (" (stress: catalyst lane closed)" if m["freefall"] else ""))
    return f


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
