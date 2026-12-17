# Trading Desk

Six bots debate one ticker in a group chat, then the desk makes a call.

| Bot | Job |
|---|---|
| Chief | Runs the desk and makes the final call: TAKE, WAIT or PASS |
| Scout | Ranks the watchlist by relative volume and flags the top name |
| News | Reads recent headlines for the catalyst |
| Sentiment | Reads bullish/bearish tags on Stocktwits |
| Charts | States entry, target and stop |
| Skeptic | Argues against the trade and votes BUY, WAIT or SKIP |

## What is code and what is the model

Every number is computed in code (`desk/data.py`, `desk/orders.py`): indicators, entry,
stop (2 ATR), a fixed 3R target, position size, and a 40-session time exit on paper trades. The desk only buys uptrends (price above the 50-day average, 20-day above 50-day). The
model only talks about those numbers and decides TAKE / WAIT / PASS. Gates the bots
cannot override: not an uptrend becomes WAIT, and position size is capped by your
risk % and at 25% of the account.

## The chart

Each result shows the last ~60 daily candles with entry, target and stop drawn as lines and the reward/risk zone shaded. Hover or touch a candle for its open/high/low/close; a table view sits underneath.

## Paper first

Every call is logged to `data/calls.csv`. A TAKE opens a paper trade. "Settle" checks
later daily bars and closes it at the stop (-1R) or target. Assumptions: the limit order
filled at entry, and a day that touches both stop and target counts as a loss.

The app never talks to a broker. A TAKE shows an order ticket you can copy; placing it
with real money is your decision and your click.

## Run

    pip install -r requirements.txt
    cp .env.example .env        # set DESK_PASSWORD, and ANTHROPIC_API_KEY (or DESK_PROVIDER=xai + XAI_API_KEY + GROK_MODEL, or DESK_PROVIDER=qwen + DASHSCOPE_API_KEY)
    uvicorn server:app --port 8000

Open http://localhost:8000. The browser asks for the password (any username). To try it with fake data and no key or password:
`DESK_MOCK=1 DESK_AUTH=off uvicorn server:app`. Never set `DESK_MOCK` on a deployed desk: the morning scan
would write fake calls into the real sheet.

## Running around the clock

The server runs the morning scan itself at `DESK_SCHEDULE` (default 09:45 New York,
weekdays) and settles open paper trades first. Deploy the included Dockerfile to any
host that keeps one container running, and mount a volume at `/app/data` so the sheet
survives restarts.

## Limits

- Scout ranks on the last completed session's volume, so a 9:45 scan reflects yesterday's tape; entry uses the live price.

- Long-only, daily bars, one ticker per debate.
- Price and news data come from Yahoo Finance via `yfinance`, which is unofficial and can break or lag.
- Stocktwits may rate-limit; Sentiment then says it has no read.
- Not financial advice. Judge the desk by the sheet, not by the chat.
