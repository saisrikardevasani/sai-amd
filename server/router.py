"""
3-way task router — classifies every command into SIMPLE / BROWSER / DESKTOP.
Uses Qwen text model at temperature 0 for deterministic routing.
"""
import logging

from models import RoutingDecision
import qwen_client

logger = logging.getLogger("sai.router")

_SYSTEM = "You are the Task Router for Sai, an agentic desktop assistant. Output JSON only."

_PROMPT = """Classify this user command into exactly one track.

SCREEN CONTEXT: {ctx}

TRACKS:
  SIMPLE  — single atomic OS action requiring NO screen interaction:
             launch an app via Spotlight, open a brand-new URL directly,
             press a global hotkey, adjust system volume/brightness.

  BROWSER — any task involving a website or web browser:
             navigate to a page, fill a web form, toggle a setting on a website,
             search on Google/YouTube, scrape web content, interact with a web app.

  DESKTOP — native application interaction outside the browser:
             code editors, Finder, System Settings, desktop GUIs, any app UI
             that is NOT a web browser, or complex multi-step OS tasks.

User command: "{command}"

Output JSON: {{"track": "SIMPLE" | "BROWSER" | "DESKTOP", "reasoning": "one sentence"}}"""


async def classify(command: str, app_context: dict) -> RoutingDecision:
    """
    Classify `command` into SIMPLE, BROWSER, or DESKTOP.
    Falls back to DESKTOP on any error.
    """
    ctx = _format_context(app_context)
    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": _PROMPT.format(ctx=ctx, command=command)},
    ]
    try:
        decision = await qwen_client.call_text(messages, RoutingDecision, temperature=0.0)
        logger.info(f"Routing: {decision.track} | {decision.reasoning}")
        return decision
    except Exception as exc:
        logger.error(f"Router failed, defaulting to DESKTOP: {exc}")
        return RoutingDecision(track="DESKTOP", reasoning="Router unavailable — defaulting to DESKTOP")


def _format_context(ctx: dict) -> str:
    app = ctx.get("app_name", "")
    if not app:
        return "No active app info."
    parts = [f"Active app: {app}"]
    if url := ctx.get("tab_url", ""):
        parts.append(f"Browser URL: {url}")
    if title := ctx.get("tab_title", ""):
        parts.append(f"Tab title: {title}")
    return " | ".join(parts)
