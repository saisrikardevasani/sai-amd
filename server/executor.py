"""
Simple executor — handles SIMPLE track.
Converts a natural language command to a single PyAutoGUI action via Qwen.
No screenshot needed; pure text → JSON action.
"""
import logging
from typing import Optional

from models import SimpleAction
import qwen_client

logger = logging.getLogger("sai.executor")

_SYSTEM = "You are a command executor for Sai, a macOS desktop assistant. Output JSON only."

_PROMPT = """Convert this user request to a SINGLE tool-call JSON.

AVAILABLE COMMANDS:
  {{"command": "type_text", "text": "AppName"}}         — open Spotlight and launch an app
  {{"command": "open_url", "url": "https://..."}}       — open a URL in the default browser
  {{"command": "press_hotkey", "keys": ["cmd", "n"]}}  — press a keyboard shortcut
  {{"command": "keyboard_type", "text": "..."}}         — type text into focused field
  {{"command": "escalate"}}                             — if on-screen interaction is required

User request: "{command}"

Output exactly one JSON command."""


async def execute_simple(command: str) -> Optional[dict]:
    """
    Generate a single action dict for SIMPLE track commands.
    Returns None and logs a warning if the model escalates or fails.
    """
    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": _PROMPT.format(command=command)},
    ]
    try:
        action = await qwen_client.call_text(messages, SimpleAction, temperature=0.0)
        if action.command == "escalate":
            logger.info("SIMPLE executor escalated — will fall through to DESKTOP")
            return None
        result = action.model_dump(exclude_none=True)
        logger.info(f"SIMPLE action: {result}")
        return result
    except Exception as exc:
        logger.error(f"SIMPLE executor failed: {exc}")
        return None
