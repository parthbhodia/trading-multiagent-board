"""Runs one debate: Scout -> News -> Sentiment -> Charts -> Skeptic -> rebuttal -> Chief."""
import asyncio
import json
import os
import re

from . import agents, data, ledger, orders
from .llm import complete


class Desk:
    def __init__(self):
        self.log: list[dict] = []

    def transcript(self) -> str:
        return "\n".join(f"{m['agent']}: {m['text']}" for m in self.log) or "(chat just opened)"

    async def speak(self, name: str, task: str, payload, fallback: str) -> dict:
        prompt = (
            f"CHAT SO FAR:\n{self.transcript()}\n\n"
            f"YOUR DATA:\n{json.dumps(payload, indent=1)}\n\nYOUR TURN: {task}"
        )
        text = await complete(agents.system(name), prompt, fallback)
        msg = {"type": "message", "agent": name, "text": text}
        self.log.append(msg)
        return msg


async def run(ticker: str | None, account: float, risk_pct: float):
    """Async generator of chat events, ending with one `result` event."""
    desk = Desk()

    if ticker:
        board = [await asyncio.to_thread(data.snapshot, ticker.upper())]
    else:
        board = await asyncio.to_thread(data.scan)
        if not board:
            yield {"type": "error", "text": "Scout could not load any market data."}
            return
    snap = board[0]
    t = snap["ticker"]

    yield await desk.speak(
        "Chief", "Open the desk in one sentence and hand over to Scout.",
        {"watchlist": [b["ticker"] for b in board]},
        "Desk is open. Scout, what's moving?",
    )
    yield {"type": "board", "board": [{"ticker": b["ticker"], "rel_volume": b["rel_volume"]} for b in board[:6]]}
    yield await desk.speak(
        "Scout", f"Flag {t} for the desk and say why it stands out on volume.",
        {"pick": snap, "board": board[:5]},
        f"{t} traded {snap['rel_volume']}x its usual volume last session ({snap['session_change_pct']:+}%), now {snap['last']}. Flagging it for the desk.",
    )

    def _safe(fn, default):
        try:
            return fn()
        except Exception as exc:  # extra context must never break a debate
            print(f"[context] {t}: {type(exc).__name__}: {exc}", flush=True)
            return default

    mkt_default = {"spy_vs_sma50_pct": 0.0, "spy_5d_pct": 0.0, "vix": 0.0, "freefall": False}
    news, crowd, cats, mkt = await asyncio.gather(
        asyncio.to_thread(data.headlines, t), asyncio.to_thread(data.crowd, t),
        asyncio.to_thread(_safe, lambda: data.catalysts(t), {}), asyncio.to_thread(_safe, data.market_context, mkt_default),
    )
    facts = data.describe_facts(cats, mkt)
    qual = data.qualifying_catalysts(cats)
    earn = cats.get("earnings_in_days")
    if snap.get("uptrend", True):
        lane = "trend"
    elif qual and not mkt["freefall"] and not (earn is not None and 0 <= earn <= 3):
        lane = "catalyst"
    else:
        lane = "none"
    yield await desk.speak(
        "News", f"Explain what is driving {t}, or say the headlines don't explain it. Use the verified facts (earnings date, insider buying, analyst changes, market) and say which ones matter. A fact marked UNKNOWN or missing means we do not know, never that nothing happened.",
        {"headlines": news, "verified_facts": facts},
        f"Headlines on {t}: {'; '.join(news) or 'nothing found'}. No clear catalyst in that.",
    )
    yield await desk.speak(
        "Sentiment", f"Read the crowd on {t}.", {"crowd": crowd},
        f"Crowd read on {t}: {crowd}." if crowd else f"No crowd data available for {t} right now.",
    )

    lv = orders.levels(snap)
    yield await desk.speak(
        "Charts", f"Give the technical read on {t} and state the entry, target and stop exactly as given.",
        {"indicators": snap, "levels": lv},
        f"{t} at {snap['last']} vs SMA20 {snap['sma20']} / SMA50 {snap['sma50']}, RSI {snap['rsi14']}. "
        f"Entry {lv['entry']}, target {lv['target']}, stop {lv['stop']}. Reward is {lv['reward_risk']} : 1.",
    )

    skeptic = await desk.speak(
        "Skeptic", agents.SKEPTIC_VOTE,
        {"indicators": snap, "levels": lv, "headlines": news, "crowd": crowd, "verified_facts": facts, "lane": lane},
        f"Volume without a confirmed catalyst is how you buy the top. Reward is only {lv['reward_risk']} : 1 "
        f"and RSI is {snap['rsi14']}.\nVOTE: WAIT",
    )
    m = re.search(r"VOTE:\s*(BUY|WAIT|SKIP)", skeptic["text"], re.I)
    vote = m.group(1).upper() if m else "WAIT"
    skeptic["text"] = re.sub(r"\n?\s*VOTE:\s*(BUY|WAIT|SKIP)\.?\s*$", "", skeptic["text"], flags=re.I).strip()
    skeptic["vote"] = vote
    yield skeptic

    yield await desk.speak(
        "Charts", "Answer Skeptic's strongest point directly. Concede it if it is right.",
        {"indicators": snap, "levels": lv},
        f"Fair on the catalyst. The stop is {orders.STOP_ATR} ATR wide, which is the best the tape gives us here.",
    )

    lane_note = {
        "trend": "LANE: TREND. The stock is in an uptrend, the only kind the desk normally buys.",
        "catalyst": ("LANE: CATALYST. The stock is NOT in an uptrend. It is only on the desk because: " + "; ".join(qual) +
                     ". The trend is against us, so TAKE only if the catalyst is real and Skeptic's main objection was answered."),
        "none": "LANE: NONE. Not in an uptrend and no qualifying catalyst, so the desk will not trade it. Give your honest read anyway.",
    }[lane]
    raw = await complete(
        agents.system("Chief"),
        f"CHAT SO FAR:\n{desk.transcript()}\n\nSkeptic voted {vote}.\n\n{lane_note}\n\n{agents.CHIEF_VERDICT}",
        json.dumps({
            "decision": os.getenv("DESK_MOCK_DECISION", "PASS"), "conviction": 5,
            "reason": "Mock mode: no model is weighing the debate.",
        }),
    )
    verdict = _parse_verdict(raw)
    decision, reason = verdict["decision"], verdict["reason"]

    # Hard gates in code. The bots can talk; they cannot override these.
    qty = orders.quantity(lv, account, risk_pct)
    if decision == "TAKE" and lv["reward_risk"] < orders.MIN_RR:
        decision = "WAIT"
        reason = f"Reward is {lv['reward_risk']} : 1, under the desk minimum of {orders.MIN_RR} : 1. {reason}"
    elif decision == "TAKE" and lane == "none":
        why = ("no insider-buying or analyst-upgrade catalyst" if not qual
               else "market stress (VIX above 30 or SPY down 4% in 5 days)" if mkt["freefall"] else "earnings within 3 days")
        decision = "WAIT"
        reason = f"Not in an uptrend and the catalyst lane is closed: {why}. {reason}"
    elif decision == "TAKE" and qty <= 0:
        decision, reason = "WAIT", "Risk budget is too small for this stop distance."

    if lane == "catalyst" and decision == "TAKE":
        reason = f"Catalyst lane (not an uptrend): {'; '.join(qual)}. {reason}"
    kind = {"none": "gated"}.get(lane) or ("taken" if lane == "trend" and decision == "TAKE" else
           "skipped" if lane == "trend" else "catalyst" if decision == "TAKE" else "catalyst_skip")

    words = {"TAKE": "Taking it", "WAIT": "Waiting", "PASS": "Skipping"}
    yield {"type": "message", "agent": "Chief", "text": f"{words[decision]} ({verdict['conviction']}/10). {reason}"}

    try:
        bars = await asyncio.to_thread(data.chart_bars, t)
    except Exception as exc:  # the chart is a nicety; never lose the call over it
        print(f"[chart] no bars for {t}: {exc}", flush=True)
        bars = []

    row = await asyncio.to_thread(
        ledger.record, t, decision, vote, verdict["conviction"], lv, qty, reason, kind
    )
    yield {
        "type": "result",
        "decision": decision,
        "symbol": t,
        "skeptic_vote": vote,
        "levels": lv,
        "bars": bars,
        "reason": reason,
        "conviction": verdict["conviction"],
        "lane": lane,
        "facts": facts,
        "call_id": row["id"],
        "ticket": orders.ticket(snap, lv, qty, verdict["conviction"], reason) if decision == "TAKE" else None,
    }


def _parse_verdict(raw: str) -> dict:
    try:
        v = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
        decision = str(v.get("decision", "")).upper()
        return {
            "decision": decision if decision in ("TAKE", "WAIT", "PASS") else "PASS",
            "conviction": max(1, min(10, int(v.get("conviction", 1)))),
            "reason": str(v.get("reason", "")).strip() or "No reason given.",
        }
    except Exception:
        print(f"[chief] UNREADABLE VERDICT, defaulting to PASS. Raw reply: {raw[:300]!r}", flush=True)
        return {"decision": "PASS", "conviction": 1, "reason": "Chief's verdict was unreadable, so the desk skips."}
