"""FastAPI server: streams the debate to the browser and runs the morning scan on a schedule."""
import asyncio
import base64
import json
import os
import re
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, HTTPException, Query, Request  # noqa: E402
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse  # noqa: E402

from desk import data, ledger, llm, orchestrator  # noqa: E402

ROOT = Path(__file__).parent
LAST_RUN = ledger.DIR / "last_run.json"
SCHEDULE = os.getenv("DESK_SCHEDULE", "09:45")  # New York time; empty string disables
WEEKENDS = os.getenv("DESK_WEEKENDS") == "1"    # set to 1 if your watchlist is crypto
ACCOUNT = float(os.getenv("DESK_ACCOUNT", "10000"))
RISK_PCT = float(os.getenv("DESK_RISK_PCT", "1"))
PASSWORD = os.getenv("DESK_PASSWORD", "")
AUTH_OFF = os.getenv("DESK_AUTH") == "off"      # local use only


async def debate(ticker, account, risk):
    """Yield events from one debate and save the transcript when it ends."""
    events = []
    try:
        async for event in orchestrator.run(ticker, account, risk):
            events.append(event)
            yield event
    except Exception as exc:
        events.append({"type": "error", "text": str(exc)})
        yield events[-1]
    ledger.DIR.mkdir(parents=True, exist_ok=True)
    LAST_RUN.write_text(json.dumps({"ran_at": datetime.now(ledger.TZ).isoformat(timespec="minutes"), "events": events}))


async def scheduler():
    hour, minute = map(int, SCHEDULE.split(":"))
    while True:
        now = datetime.now(ledger.TZ)
        nxt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        while not WEEKENDS and nxt.weekday() >= 5:
            nxt += timedelta(days=1)
        await asyncio.sleep((nxt - now).total_seconds())
        try:
            await asyncio.to_thread(ledger.settle)
            async for _ in debate(None, ACCOUNT, RISK_PCT):
                pass
            await asyncio.to_thread(ledger.record_baselines)
        except Exception as exc:  # keep the loop alive whatever one run does
            print(f"[scheduler] morning run failed: {exc}")


def data_check():
    """Log one real quote at startup so the logs show whether market data is reachable from this host."""
    print(f"[startup] {llm.status()} password_set={bool(PASSWORD)} schedule={SCHEDULE or 'off'}", flush=True)
    if data.MOCK:
        print("[startup] DESK_MOCK=1: fake data, no model calls", flush=True)
        return
    try:
        print(f"[startup] market data ok: {data.snapshot(data.WATCHLIST[0])}", flush=True)
    except Exception as exc:
        print(f"[startup] market data FAILED: {type(exc).__name__}: {exc}", flush=True)


@asynccontextmanager
async def lifespan(_app):
    check = asyncio.create_task(asyncio.to_thread(data_check))
    task = asyncio.create_task(scheduler()) if SCHEDULE else None
    yield
    check.cancel()
    if task:
        task.cancel()


app = FastAPI(title="Trading Desk", lifespan=lifespan)


@app.middleware("http")
async def require_password(request: Request, call_next):
    """HTTP Basic auth on everything but /health. Any username; the password is DESK_PASSWORD.
    With no password set the desk refuses to serve, so a fresh deploy is never open to the internet."""
    if request.url.path == "/health" or AUTH_OFF:
        return await call_next(request)
    if not PASSWORD:
        return PlainTextResponse("Locked: set the DESK_PASSWORD variable, then reload.", status_code=503)
    header = request.headers.get("authorization", "")
    try:
        scheme, _, token = header.partition(" ")
        supplied = base64.b64decode(token).decode().partition(":")[2] if scheme.lower() == "basic" else None
    except Exception:
        supplied = None
    if supplied is None or not secrets.compare_digest(supplied.encode(), PASSWORD.encode()):
        return PlainTextResponse("Password required.", status_code=401, headers={"WWW-Authenticate": 'Basic realm="Trading Desk"'})
    return await call_next(request)


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/run")
async def run(
    ticker: str = Query(""),
    account: float = Query(ACCOUNT, gt=0),
    risk: float = Query(RISK_PCT, gt=0, le=5),
):
    ticker = ticker.strip().upper()
    if ticker and not re.fullmatch(r"[A-Z0-9.\-]{1,10}", ticker):
        raise HTTPException(400, "Invalid ticker")

    async def stream():
        async for event in debate(ticker or None, account, risk):
            yield f"data: {json.dumps(event)}\n\n"
        yield f"data: {json.dumps({'type': 'done'})}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


_MOVERS = {"at": 0.0, "rows": []}


@app.get("/api/movers")
def movers():
    """Watchlist ranked by size of the latest move, cached for 5 minutes."""
    import time

    if time.time() - _MOVERS["at"] > 300 or not _MOVERS["rows"]:
        rows = data.scan()
        _MOVERS["rows"] = sorted(rows, key=lambda r: abs(r["session_change_pct"]), reverse=True)
        _MOVERS["at"] = time.time()
    keep = ("ticker", "last", "session_change_pct", "rel_volume", "uptrend")
    return {"movers": [{k: r[k] for k in keep} for r in _MOVERS["rows"]], "as_of": datetime.now(__import__("zoneinfo").ZoneInfo("America/New_York")).strftime("%-I:%M %p ET")}


@app.get("/api/last")
def last():
    return json.loads(LAST_RUN.read_text()) if LAST_RUN.exists() else {"ran_at": None, "events": []}


@app.get("/api/ledger")
def get_ledger():
    rows = ledger.rows()
    open_positions = []
    for r in rows:
        if r["status"] != "OPEN" or r["kind"] not in ledger.PAPER:
            continue
        try:
            entry, stop, target, qty = float(r["entry"]), float(r["stop"]), float(r["target"]), float(r["quantity"])
            now = data.snapshot(r["symbol"])["last"]
            risk = entry - stop
            open_positions.append({
                "id": r["id"], "symbol": r["symbol"], "date": r["date"], "entry": entry, "stop": stop, "target": target,
                "now": round(now, 2), "r": round((now - entry) / risk, 2) if risk > 0 else 0.0,
                "pnl": round((now - entry) * qty, 2),
                "to_target_pct": round((target - now) / now * 100, 1), "to_stop_pct": round((now - stop) / now * 100, 1),
            })
        except Exception as exc:
            print(f"[positions] {r.get('symbol')}: {type(exc).__name__}: {exc}", flush=True)
    return {"summary": ledger.summary(), "rows": rows[::-1], "open_positions": open_positions, "schedule": SCHEDULE or None}


@app.post("/api/settle")
async def settle():
    closed = await asyncio.to_thread(ledger.settle)
    return {"closed": closed, "summary": ledger.summary()}


@app.get("/api/ledger.csv")
def ledger_csv():
    if not ledger.FILE.exists():
        raise HTTPException(404, "No calls logged yet")
    return FileResponse(ledger.FILE, media_type="text/csv", filename="calls.csv")
