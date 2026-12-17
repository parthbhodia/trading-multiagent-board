"""One function, three providers. Set DESK_PROVIDER=anthropic (default), xai or qwen."""
import os

import httpx

PROVIDER = os.getenv("DESK_PROVIDER", "anthropic").lower()
MOCK = os.getenv("DESK_MOCK") == "1"

# OpenAI-compatible providers: (base URL, key variable, default model)
COMPATIBLE = {
    "xai": (os.getenv("XAI_BASE_URL", "https://api.x.ai/v1"), "XAI_API_KEY", os.getenv("GROK_MODEL", "")),
    # International (Singapore) endpoint. Change it if your Model Studio key is for another region.
    "qwen": (os.getenv("QWEN_BASE_URL", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"), "DASHSCOPE_API_KEY", "qwen-plus"),
}
MODEL = os.getenv("DESK_MODEL") or (COMPATIBLE[PROVIDER][2] if PROVIDER in COMPATIBLE else "claude-sonnet-5-5")

_anthropic = None


def status() -> str:
    """One line for the startup log. Says whether a key is present, never the key."""
    key_var = COMPATIBLE[PROVIDER][1] if PROVIDER in COMPATIBLE else "ANTHROPIC_API_KEY"
    return f"provider={PROVIDER} model={MODEL or 'NOT SET'} {key_var} present={bool(os.getenv(key_var))}"


async def complete(system: str, prompt: str, fallback: str, max_tokens: int = 2000) -> str:
    """Return the model's reply, or `fallback` in mock mode.

    The cap is generous on purpose: reasoning models spend tokens thinking before they
    write, and a tight cap comes back as an empty message. Length is held by the prompt.
    """
    if MOCK:
        return fallback
    if PROVIDER in COMPATIBLE:
        base, key_var, _ = COMPATIBLE[PROVIDER]
        if not MODEL:
            raise RuntimeError("No model set: add DESK_MODEL (or GROK_MODEL for xai).")
        async with httpx.AsyncClient(timeout=180) as client:
            r = await client.post(
                f"{base}/chat/completions",
                headers={"Authorization": f"Bearer {os.environ[key_var]}"},
                json={
                    "model": MODEL,
                    "max_tokens": max_tokens,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": prompt},
                    ],
                },
            )
            if r.status_code >= 400:
                raise RuntimeError(f"{PROVIDER} API error {r.status_code}: {r.text[:300]}")
            text = (r.json()["choices"][0]["message"].get("content") or "").strip()
    elif PROVIDER == "anthropic":
        global _anthropic
        if _anthropic is None:
            from anthropic import AsyncAnthropic

            _anthropic = AsyncAnthropic()
        resp = await _anthropic.messages.create(
            model=MODEL, max_tokens=max_tokens, system=system,
            messages=[{"role": "user", "content": prompt}],
        )
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
    else:
        raise ValueError(f"Unknown DESK_PROVIDER: {PROVIDER}")
    if not text:
        raise RuntimeError(f"{PROVIDER} returned an empty reply (model {MODEL}).")
    return text
