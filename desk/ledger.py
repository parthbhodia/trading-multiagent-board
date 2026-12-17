"""The one sheet: every call the desk makes, and how the paper trade turned out.

Stored as data/calls.csv so you can open it in any spreadsheet app.
"""
import csv
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import data, orders

DIR = Path(os.getenv("DESK_DATA_DIR", "data"))
FILE = DIR / "calls.csv"
TZ = ZoneInfo("America/New_York")
FIELDS = [
    "id", "date", "symbol", "decision", "skeptic_vote", "conviction", "entry", "stop",
    "target", "reward_risk", "quantity", "status", "exit_date", "result_r", "pnl", "reason", "kind",
]

# kind: taken = the AI said TAKE (the real paper trade); catalyst = a TAKE in the catalyst lane (not an uptrend, but a
# checkable catalyst); catalyst_skip = a catalyst-lane setup the AI declined; gated = blocked by the uptrend rule before the AI's vote counted;
# skipped = an uptrend setup the AI passed on, tracked as a
# hypothetical so we can see whether skipping helped; baseline = a mechanical uptrend setup nobody debated;
# legacy = calls logged before shadow tracking existed (excluded from every stat).


PAPER = ("taken", "catalyst")  # kinds that are real paper trades


def rows() -> list[dict]:
    if not FILE.exists():
        return []
    with FILE.open(newline="") as f:
        out = list(csv.DictReader(f))
    for r in out:
        if not r.get("kind"):
            r["kind"] = "taken" if r["decision"] == "TAKE" else "legacy"
    return out


def _save(all_rows: list[dict]) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    with tmp.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(all_rows)
    tmp.replace(FILE)


def record(symbol, decision, skeptic_vote, conviction, lv, qty, reason, kind=None) -> dict:
    """Log a call. TAKE opens the real paper trade; WAIT and PASS open a hypothetical (shadow) one."""
    all_rows = rows()
    took = decision == "TAKE"
    row = {
        "id": len(all_rows) + 1,
        "date": datetime.now(TZ).strftime("%Y-%m-%d"),
        "symbol": symbol,
        "decision": decision,
        "skeptic_vote": skeptic_vote,
        "conviction": conviction,
        "entry": lv["entry"],
        "stop": lv["stop"],
        "target": lv["target"],
        "reward_risk": lv["reward_risk"],
        "quantity": qty if took else 0,
        "status": "OPEN",
        "exit_date": "",
        "result_r": "",
        "pnl": "",
        "reason": reason,
        "kind": kind or ("taken" if took else "skipped"),
    }
    all_rows.append(row)
    _save(all_rows)
    return row


def settle() -> int:
    """Close open paper trades whose stop or target has since been hit. Returns how many closed.

    Assumes the limit order filled at the entry price. If a day's range covers both
    the stop and the target, it counts as a loss. A trade still open after HOLD_DAYS
    sessions is closed at that session's close (WON or LOST by its sign).
    """
    all_rows, closed = rows(), 0
    for r in all_rows:
        if r["status"] != "OPEN":
            continue
        entry, stop, target, qty = float(r["entry"]), float(r["stop"]), float(r["target"]), float(r["quantity"])
        try:
            bars = data.bars_since(r["symbol"], r["date"])
        except Exception:
            continue
        risk = entry - stop
        for k, bar in enumerate(bars):
            if k >= orders.HOLD_DAYS:
                break
            if bar["low"] <= stop:
                r.update(status="LOST", exit_date=bar["date"], result_r=-1.0, pnl=round((stop - entry) * qty, 2))
            elif bar["high"] >= target:
                r.update(status="WON", exit_date=bar["date"], result_r=float(r["reward_risk"]), pnl=round((target - entry) * qty, 2))
            else:
                continue
            closed += 1
            break
        if r["status"] == "OPEN" and len(bars) >= orders.HOLD_DAYS and risk > 0:
            bar = bars[orders.HOLD_DAYS - 1]
            res = round((bar["close"] - entry) / risk, 2)
            r.update(status="WON" if res > 0 else "LOST", exit_date=bar["date"], result_r=res, pnl=round((bar["close"] - entry) * qty, 2))
            closed += 1
    if closed:
        _save(all_rows)
    return closed


def record_baselines() -> int:
    """After the morning debate, log every other uptrend setup on the watchlist as a mechanical baseline.
    No model is involved. One open trade per ticker at a time, like the backtest."""
    all_rows = rows()
    busy = {r["symbol"] for r in all_rows if r["status"] == "OPEN"}
    added = 0
    for snap in data.scan():
        if not snap["uptrend"] or snap["ticker"] in busy:
            continue
        lv = orders.levels(snap)
        if lv["risk_per_share"] <= 0:
            continue
        all_rows.append({
            "id": len(all_rows) + 1, "date": datetime.now(TZ).strftime("%Y-%m-%d"), "symbol": snap["ticker"],
            "decision": "BASE", "skeptic_vote": "", "conviction": "", "entry": lv["entry"], "stop": lv["stop"],
            "target": lv["target"], "reward_risk": lv["reward_risk"], "quantity": 0, "status": "OPEN",
            "exit_date": "", "result_r": "", "pnl": "", "reason": "Mechanical uptrend setup, no debate.", "kind": "baseline",
        })
        added += 1
    if added:
        _save(all_rows)
    return added


def _group(rs: list[dict]) -> dict:
    done = [r for r in rs if r["status"] in ("WON", "LOST")]
    return {
        "n": len(rs),
        "open": sum(r["status"] == "OPEN" for r in rs),
        "closed": len(done),
        "win_rate": round(sum(r["status"] == "WON" for r in done) / len(done) * 100, 1) if done else None,
        "avg_r": round(sum(float(r["result_r"]) for r in done) / len(done), 2) if done else None,
    }


def summary() -> dict:
    all_rows = rows()
    paper = [r for r in all_rows if r["kind"] in PAPER]
    done = [r for r in paper if r["status"] in ("WON", "LOST")]
    wins = sum(r["status"] == "WON" for r in done)
    return {
        "calls": sum(r["kind"] != "baseline" for r in all_rows),
        "taken": len(paper),
        "open": sum(r["status"] == "OPEN" for r in paper),
        "closed": len(done),
        "win_rate": round(wins / len(done) * 100, 1) if done else None,
        "total_r": round(sum(float(r["result_r"]) for r in done), 2),
        "pnl": round(sum(float(r["pnl"]) for r in done), 2),
        "ab": {k: _group([r for r in all_rows if r["kind"] == k]) for k in ("taken", "skipped", "catalyst", "catalyst_skip", "gated", "baseline")},
    }
