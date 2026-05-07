"""
Playwright browser agent — BROWSER track.
Uses Playwright Python directly (no MCP subprocess overhead).
Qwen reads the accessibility tree as structured text and decides what to do next.
"""
import asyncio
import logging
import traceback
import typing

from models import PlaywrightAction
import qwen_client

logger = logging.getLogger("sai.playwright")

MAX_BROWSER_STEPS = 20
BROWSER_STEP_TIMEOUT = 15.0
SNAPSHOT_MAX_CHARS = 3000
HISTORY_WINDOW = 5
CLICK_TIMEOUT_MS = 5000
NAV_TIMEOUT_MS = 10000
SCROLL_PIXELS_PER_UNIT = 300

_SYSTEM = "You are a browser automation agent for Sai. Output JSON only."

_PROMPT_TEMPLATE = """You are controlling a web browser to complete this task.

TASK: {task}

CURRENT PAGE:
  URL: {url}
  Title: {title}

ACCESSIBILITY TREE (what's visible on screen):
{snapshot}

STEP HISTORY:
{history}

Choose the next action. Available tools:
  {{"tool": "navigate", "args": {{"url": "https://..."}}, "reasoning": "..."}}
  {{"tool": "click", "args": {{"selector": "element text or aria label"}}, "reasoning": "..."}}
  {{"tool": "type", "args": {{"selector": "element text", "text": "value"}}, "reasoning": "..."}}
  {{"tool": "scroll", "args": {{"direction": "down"|"up", "amount": 3}}, "reasoning": "..."}}
  {{"tool": "snapshot", "args": {{}}, "reasoning": "re-read the page state"}}
  {{"tool": "done", "args": {{}}, "reasoning": "task is complete"}}

Output exactly one JSON action."""


def _detect_cycle(history: list[str]) -> bool:
    n = len(history)
    if n < 6:
        return False
    for length in range(1, 4):
        if n >= length * 3:
            chunks = [tuple(history[-(length * (i + 1)):-(length * i) or None]) for i in range(3)]
            if len(set(chunks)) == 1:
                return True
    return False


async def _get_page_state(page) -> tuple[str, str, str]:
    """Return (url, title, snapshot_text) for the current page."""
    url = page.url
    title = await page.title()
    snapshot_text = await _get_snapshot(page)
    return url, title, snapshot_text


async def _run_step(
    page,
    task: str,
    step_history: list[str],
) -> PlaywrightAction:
    """Build the prompt for one browser step and call Qwen."""
    url, title, snapshot = await _get_page_state(page)

    history_text = "\n".join(
        f"Step {i+1}: {h}" for i, h in enumerate(step_history[-HISTORY_WINDOW:])
    ) or "No actions taken yet."

    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": _PROMPT_TEMPLATE.format(
            task=task,
            url=url,
            title=title,
            snapshot=snapshot[:SNAPSHOT_MAX_CHARS],
            history=history_text,
        )},
    ]
    return await asyncio.wait_for(
        qwen_client.call_text(messages, PlaywrightAction, temperature=0.0),
        timeout=BROWSER_STEP_TIMEOUT,
    )


async def run_browser_loop(
    task: str,
    emit_step: typing.Callable[[int, str], typing.Awaitable[None]],
    emit_error: typing.Callable[[str], typing.Awaitable[None]],
) -> bool:
    """
    Main Playwright browser automation loop for BROWSER track.
    Returns True if task completed, False otherwise.
    """
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        await emit_error("Playwright not installed. Run: pip install playwright && playwright install chromium")
        return False

    logger.info(f"Browser loop starting: {task}")
    step_history: list[str] = []
    action_sigs: list[str] = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context(viewport={"width": 1440, "height": 900})
        page = await context.new_page()

        try:
            for step in range(MAX_BROWSER_STEPS):
                logger.info(f"Browser step {step + 1}/{MAX_BROWSER_STEPS}")

                try:
                    action = await _run_step(page, task, step_history)
                except asyncio.TimeoutError:
                    logger.error("Qwen call timed out in browser loop")
                    await emit_error("Model timeout in browser loop")
                    return False
                except Exception as exc:
                    logger.error(f"Qwen call failed in browser loop: {exc}")
                    await emit_error(f"Model error: {exc}")
                    return False

                logger.info(f"Browser action: {action.tool} | {action.reasoning}")
                step_history.append(f"{action.tool}({action.args}) — {action.reasoning}")
                action_sigs.append(f"{action.tool}:{action.args}")

                if action.tool == "done":
                    await emit_step(step + 1, f"Done: {action.reasoning}")
                    return True

                if _detect_cycle(action_sigs):
                    logger.error("Browser agent stuck in cycle — aborting")
                    await emit_error("Stuck in a cycle — aborting browser task")
                    return False

                success = await _execute_action(page, action)
                if not success:
                    step_history[-1] += " [FAILED]"

                await emit_step(step + 1, action.reasoning)
                await asyncio.sleep(0.5)

            await emit_error(f"Reached max browser steps ({MAX_BROWSER_STEPS})")
            return False

        except Exception as exc:
            logger.error("Browser loop error: %s\n%s", exc, traceback.format_exc())
            await emit_error("An internal browser error occurred — check server logs")
            return False
        finally:
            await browser.close()


async def _get_snapshot(page) -> str:
    """Get accessibility tree snapshot as structured text."""
    try:
        snapshot = await page.accessibility.snapshot()
        if snapshot is None:
            return "(empty accessibility tree)"
        return _format_snapshot(snapshot)
    except Exception as exc:
        logger.warning(f"Accessibility snapshot failed: {exc}")
        try:
            return await page.evaluate("document.body.innerText.slice(0, 2000)")
        except Exception:
            return "(snapshot unavailable)"


def _format_snapshot(node: dict, depth: int = 0, max_depth: int = 8) -> str:
    if depth > max_depth:
        return ""
    indent = "  " * depth
    role = node.get("role", "")
    name = node.get("name", "")
    value = node.get("value", "")
    line = f"{indent}[{role}]"
    if name:
        line += f" {name}"
    if value:
        line += f' = "{value}"'
    parts = [line]
    for child in node.get("children", [])[:20]:
        child_text = _format_snapshot(child, depth + 1, max_depth)
        if child_text:
            parts.append(child_text)
    return "\n".join(parts)


async def _execute_action(page, action: PlaywrightAction) -> bool:
    """Execute a Playwright action. Returns True on success."""
    args = action.args
    try:
        if action.tool == "navigate":
            url = args.get("url", "")
            if url and not url.startswith(("http://", "https://")):
                url = "https://" + url
            await page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            return True

        elif action.tool == "click":
            selector = args.get("selector", "")
            if not selector:
                return False
            try:
                await page.get_by_text(selector, exact=False).first.click(timeout=CLICK_TIMEOUT_MS)
            except Exception:
                try:
                    await page.get_by_role("button", name=selector).click(timeout=3000)
                except Exception:
                    await page.locator(f"text={selector}").first.click(timeout=3000)
            await page.wait_for_load_state("networkidle", timeout=3000)
            return True

        elif action.tool == "type":
            selector = args.get("selector", "")
            text = args.get("text", "")
            if not selector or not text:
                return False
            try:
                await page.get_by_label(selector, exact=False).fill(text, timeout=3000)
            except Exception:
                try:
                    await page.get_by_placeholder(selector, exact=False).fill(text, timeout=3000)
                except Exception:
                    await page.locator(f"text={selector}").fill(text, timeout=3000)
            return True

        elif action.tool == "scroll":
            direction = args.get("direction", "down")
            amount = int(args.get("amount", 3))
            delta = amount * SCROLL_PIXELS_PER_UNIT if direction == "down" else -amount * SCROLL_PIXELS_PER_UNIT
            await page.evaluate(f"window.scrollBy(0, {delta})")
            return True

        elif action.tool == "snapshot":
            return True

        return False

    except Exception as exc:
        logger.warning(f"Action {action.tool} failed: {exc}")
        return False
