"""
Vision agent loop — DESKTOP track.
Ported from V1 run_agent_loop with Nova Pro replaced by Qwen-VL.
All guardrails, cycle detection, and history compression are preserved exactly.
"""
import asyncio
import logging
import traceback
import typing

from models import AgentAction, ConversationSummary
from annotator import annotate_screenshot
import qwen_client

logger = logging.getLogger("sai.vision")

MAX_AGENT_STEPS = 25
ACTION_SETTLE_TIME = 2.0
SCREENSHOT_TIMEOUT = 8.0
HISTORY_COMPRESS_THRESHOLD = 9
HISTORY_RECENT_KEEP_PAIRS = 3
QWEN_VL_TIMEOUT = 30.0
CROSSHAIR_RADIUS = 20

SYSTEM_PROMPT_TEMPLATE = """You are the Senior Vision Specialist for Sai, an agentic macOS desktop assistant.

SCREEN CONTEXT: {ctx}

STRATEGIC APPROACH:
1. On your FIRST step, analyze the screenshot and form a numbered PLAN in the "explanation" field.
2. Every subsequent "explanation" must say WHY the action advances the plan.
3. If an action doesn't clearly move toward the goal, do NOT take it.

RULES:
- If the relevant app is ALREADY open, work within it. Never open Spotlight or navigate away unless necessary.
- You can READ all text visible in the screenshot. Do NOT click elements just to read their content.
- Use keyboard_type for ALL on-screen text entry. type_text is ONLY for Spotlight app launching.
- NEVER use paste hotkeys (Command+V / Cmd+V) directly.
- ONE action per step. After each action, verify the result in the next screenshot.
- Set done=true only when the screenshot CONFIRMS the task is fully complete.

COORDINATE SYSTEM: Normalized [0, 1000] x [0, 1000]. (0,0)=top-left, (1000,1000)=bottom-right.
The red ruler tick marks on the screenshot edges are your spatial reference.

Output ONLY valid JSON:
{{"explanation":"...","command":"click|type_text|keyboard_type|open_url|press_hotkey|scroll|wait","x":0-1000,"y":0-1000,"text":"...","url":"...","keys":[...],"amount":0,"done":false}}"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _sig(a: AgentAction) -> str:
    if a.command == "click":
        return f"click({a.x},{a.y})"
    if a.command in ("keyboard_type", "type_text"):
        return f"{a.command}({(a.text or '')[:30]})"
    if a.command == "scroll":
        return f"scroll({a.amount})"
    if a.command == "press_hotkey":
        return f"hotkey({a.keys})"
    if a.command == "open_url":
        return f"url({(a.url or '')[:40]})"
    return a.command


def _detect_cycle(actions: list[str]) -> typing.Optional[int]:
    n = len(actions)
    if n < 4:
        return None
    for length in range(1, min(n // 2 + 1, 7)):
        if actions[-length:] == actions[-length * 2: -length]:
            return length
    return None


def _coords_valid(action: AgentAction) -> bool:
    if action.command != "click":
        return True
    return (
        action.x is not None
        and action.y is not None
        and 0 <= action.x <= 1000
        and 0 <= action.y <= 1000
    )


def _build_user_message(
    step: int,
    task: str,
    recent_actions: list[str],
) -> str:
    """Compose the per-step user message with any cycle warnings injected."""
    if step == 0:
        msg = (
            f"Task: {task}\n"
            "Analyze the screenshot carefully. In 'explanation', describe your HIGH-LEVEL PLAN "
            "(numbered steps), then take the FIRST action.\n"
            "Remember: you can READ all visible text — do NOT click just to read."
        )
    else:
        msg = (
            f"Task (reminder): {task}\n"
            "Evaluate whether your last action succeeded, then take the next step."
        )

    cycle = _detect_cycle(recent_actions)
    if cycle is not None:
        msg += (
            f"\n\nCRITICAL: You are stuck in a loop of {cycle} repeating actions: "
            f"{recent_actions[-cycle:]}. "
            "MUST completely change approach. Take a fundamentally different action NOW."
        )
    elif len(recent_actions) >= 2 and len(set(recent_actions[-2:])) == 1:
        msg += (
            f"\n\nWARNING: Same action repeated twice ({recent_actions[-1]}). "
            "It is not working. Try a completely different approach."
        )

    return msg


async def _compress_history(history: list[dict], task: str) -> list[dict]:
    """Compress old history entries into a single summary block to prevent context overflow."""
    if len(history) <= HISTORY_COMPRESS_THRESHOLD:
        return history

    system_msgs = [m for m in history if m["role"] == "system"]
    non_system = [m for m in history if m["role"] != "system"]
    keep_count = HISTORY_RECENT_KEEP_PAIRS * 2
    to_summarize = non_system[:-keep_count] if len(non_system) > keep_count else []
    recent = non_system[-keep_count:]

    if not to_summarize:
        return history

    lines: list[str] = []
    for msg in to_summarize:
        role = msg["role"].upper()
        content = msg["content"]
        if isinstance(content, list):
            text_parts = [p["text"] for p in content if isinstance(p, dict) and p.get("type") == "text"]
            content = " ".join(text_parts)
        lines.append(f"{role}: {str(content)[:400]}")

    prompt = (
        f"Summarize the following agent steps as a compact context block.\n"
        f"Overarching task: '{task}'\n"
        f"Preserve: what was tried, what worked or failed, and current progress.\n\n"
        + "\n".join(lines)
    )
    try:
        result = await qwen_client.call_text(
            [
                {"role": "system", "content": "Output JSON with a single 'summary' key."},
                {"role": "user", "content": prompt},
            ],
            ConversationSummary,
        )
        summary_msg = {
            "role": "user",
            "content": f"[COMPRESSED HISTORY — {len(to_summarize)} steps]\n{result.summary}",
        }
        logger.info(f"History compressed: {len(to_summarize)} messages → 1 summary block")
        return system_msgs + [summary_msg] + recent
    except Exception as exc:
        logger.error(f"History compression failed, using naive trim: {exc}")
        return system_msgs + non_system[:3] + recent


async def _check_hard_cycle_bail(
    recent_actions: list[str],
    emit_error: typing.Callable[[str], typing.Awaitable[None]],
) -> bool:
    """Return True if a hard cycle bail should abort the loop."""
    if len(recent_actions) < 6:
        return False
    cyc = _detect_cycle(recent_actions)
    if cyc is None:
        return False
    total = cyc * 3
    if len(recent_actions) < total:
        return False
    tail = recent_actions[-total:]
    chunks = [tuple(tail[i * cyc: (i + 1) * cyc]) for i in range(3)]
    if len(set(chunks)) == 1:
        logger.error(f"Hopelessly stuck in cycle of {cyc} — aborting")
        await emit_error(f"Stuck in cycle of {cyc} actions — aborting task")
        return True
    return False


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

async def run_vision_loop(
    task: str,
    app_context: dict,
    send_command: typing.Callable[[dict], typing.Awaitable[None]],
    request_screenshot: typing.Callable[[], typing.Awaitable[str]],
    emit_step: typing.Callable[[int, str], typing.Awaitable[None]],
    emit_error: typing.Callable[[str], typing.Awaitable[None]],
) -> bool:
    """
    Main vision agent loop for DESKTOP track.
    Returns True if task completed successfully, False otherwise.
    """
    logger.info(f"Vision loop starting: {task}")

    ctx_parts = []
    if name := app_context.get("app_name", ""):
        ctx_parts.append(f"Active app: {name}")
    if url := app_context.get("tab_url", ""):
        ctx_parts.append(f"URL: {url}")
    ctx = " | ".join(ctx_parts) if ctx_parts else "No app context"

    conversation_history: list[dict] = [
        {"role": "system", "content": SYSTEM_PROMPT_TEMPLATE.format(ctx=ctx)}
    ]
    last_action: typing.Optional[dict] = None
    recent_actions: list[str] = []

    try:
        for step in range(MAX_AGENT_STEPS):
            logger.info(f"Vision step {step + 1}/{MAX_AGENT_STEPS}")

            try:
                screenshot_b64 = await asyncio.wait_for(
                    request_screenshot(), timeout=SCREENSHOT_TIMEOUT
                )
            except asyncio.TimeoutError:
                logger.error("Screenshot timed out")
                await emit_error("Screenshot timeout — aborting")
                return False

            annotated = annotate_screenshot(screenshot_b64, last_action)
            user_msg = _build_user_message(step, task, recent_actions)

            conversation_history.append({
                "role": "user",
                "content": [{"type": "text", "text": user_msg}],
            })
            conversation_history = await _compress_history(conversation_history, task)

            try:
                action = await asyncio.wait_for(
                    qwen_client.call_vision(
                        conversation_history, annotated, AgentAction, temperature=0.2,
                    ),
                    timeout=QWEN_VL_TIMEOUT,
                )
            except asyncio.TimeoutError:
                logger.error("Qwen-VL call timed out")
                await emit_error("Model timeout — retrying next step")
                continue
            except Exception as exc:
                logger.error(f"Qwen-VL call failed: {exc}")
                conversation_history.append({
                    "role": "user",
                    "content": (
                        f"Your response was not valid JSON. Error: {exc}. "
                        "Output ONLY a valid JSON object. No text outside the JSON."
                    ),
                })
                continue

            logger.info(f"Action: {action.command} | {action.explanation[:80]}")
            conversation_history.append({"role": "assistant", "content": action.model_dump_json()})

            if not _coords_valid(action):
                logger.warning(f"Coordinates out of bounds: ({action.x}, {action.y})")
                conversation_history.append({
                    "role": "user",
                    "content": (
                        f"GUARDRAIL: click at ({action.x}, {action.y}) is outside [0, 1000]. "
                        "All coordinates MUST be in range [0, 1000]. Re-examine and output corrected action."
                    ),
                })
                continue

            if action.done:
                logger.info("Vision agent signaled done=true")
                await emit_step(step + 1, f"Task complete: {action.explanation}")
                return True

            payload = action.model_dump(exclude_none=True)
            last_action = payload
            recent_actions.append(_sig(action))
            await emit_step(step + 1, action.explanation)
            await send_command(payload)
            await asyncio.sleep(ACTION_SETTLE_TIME)

            if await _check_hard_cycle_bail(recent_actions, emit_error):
                return False

        logger.warning("Reached max agent steps without completing task")
        await emit_error(f"Reached max steps ({MAX_AGENT_STEPS}) without completing task")
        return False

    except asyncio.CancelledError:
        logger.info("Vision agent loop cancelled")
        return False
    except Exception as exc:
        logger.error("Vision loop error: %s\n%s", exc, traceback.format_exc())
        await emit_error("An internal vision agent error occurred — check server logs")
        return False
