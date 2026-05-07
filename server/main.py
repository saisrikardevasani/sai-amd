"""
Sai V2 AMD — FastAPI Server
Dual WebSocket gateway: /ws/ui (browser) + /ws/client (local Python client).
Routes tasks across SIMPLE / BROWSER / DESKTOP tracks powered by Qwen on AMD MI300X.
"""
import asyncio
import json
import logging
import os
import secrets
import sys
import traceback

# Allow importing sibling modules without install
sys.path.insert(0, os.path.dirname(__file__))

from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect
from dotenv import load_dotenv
from pydantic import ValidationError

from models import (
    StatusEvent, StepEvent, TrackEvent, DoneEvent, ErrorEvent,
    CommandMessage, ScreenCapturedMessage, ClientReadyMessage,
)
import router as task_router
import executor
import vision_agent
import playwright_agent

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("sai.server")

# ---------------------------------------------------------------------------
# Auth — random secret generated at startup, printed to console for setup
# ---------------------------------------------------------------------------

_SERVER_TOKEN = os.environ.get("SAI_SERVER_TOKEN") or secrets.token_urlsafe(32)
if not os.environ.get("SAI_SERVER_TOKEN"):
    logger.warning("SAI_SERVER_TOKEN not set — generated ephemeral token: %s", _SERVER_TOKEN)
    logger.warning("Set SAI_SERVER_TOKEN in server/.env to use a fixed token across restarts.")

app = FastAPI(title="Sai V2 AMD Edition", version="2.0.0")

# ---------------------------------------------------------------------------
# Connection registry
# ---------------------------------------------------------------------------

_ui_ws: WebSocket | None = None
_client_ws: WebSocket | None = None
_screenshot_event: asyncio.Event = asyncio.Event()
_latest_screenshot: str | None = None
_latest_app_context: dict = {}
_task_lock: asyncio.Lock = asyncio.Lock()


# ---------------------------------------------------------------------------
# Auth helper
# ---------------------------------------------------------------------------

async def _check_token(websocket: WebSocket, token: str | None) -> bool:
    if token != _SERVER_TOKEN:
        logger.warning("WebSocket rejected — invalid token from %s", websocket.client)
        await websocket.close(code=1008)
        return False
    return True


# ---------------------------------------------------------------------------
# UI broadcast helpers
# ---------------------------------------------------------------------------

async def _send_ui(payload: dict) -> None:
    global _ui_ws
    if _ui_ws is None:
        return
    try:
        await _ui_ws.send_json(payload)
    except Exception as exc:
        logger.warning(f"Failed to send to UI: {exc}")


async def _emit_status(message: str, color: str = "yellow") -> None:
    await _send_ui(StatusEvent(message=message, color=color).model_dump())


async def _emit_step(n: int, message: str) -> None:
    await _send_ui(StepEvent(n=n, message=message).model_dump())


async def _emit_track(track: str) -> None:
    await _send_ui(TrackEvent(track=track).model_dump())


async def _emit_done(message: str = "Task complete") -> None:
    await _send_ui(DoneEvent(message=message).model_dump())


async def _emit_error(message: str) -> None:
    await _send_ui(ErrorEvent(message=message).model_dump())


# ---------------------------------------------------------------------------
# Client communication helpers
# ---------------------------------------------------------------------------

async def _send_client(payload: dict) -> None:
    global _client_ws
    if _client_ws is None:
        logger.error("No local client connected")
        return
    try:
        await _client_ws.send_json(payload)
    except Exception as exc:
        logger.error(f"Failed to send to client: {exc}")


async def _request_screenshot() -> str:
    """Request a screenshot from the client and wait for it."""
    global _latest_screenshot, _screenshot_event
    _screenshot_event.clear()
    await _send_client({"command": "capture_screen"})
    try:
        await asyncio.wait_for(_screenshot_event.wait(), timeout=8.0)
    except asyncio.TimeoutError:
        raise TimeoutError("Screenshot request timed out")
    if _latest_screenshot is None:
        raise RuntimeError("No screenshot received from client")
    return _latest_screenshot


async def _execute_command(payload: dict) -> None:
    await _send_client(payload)


# ---------------------------------------------------------------------------
# Task orchestration
# ---------------------------------------------------------------------------

async def _process_command(text: str) -> None:
    """Route and execute a user command end-to-end. Must hold _task_lock."""
    global _latest_app_context

    await _emit_status("Routing task...", "yellow")
    logger.info(f"Command received: {text}")

    app_context = dict(_latest_app_context)
    decision = await task_router.classify(text, app_context)
    await _emit_track(decision.track)
    logger.info(f"Track: {decision.track}")

    if decision.track == "SIMPLE":
        await _emit_status("Executing simple action...", "blue")
        action = await executor.execute_simple(text)
        if action is not None:
            await _send_client(action)
            await _emit_done("Simple action executed")
            return
        logger.info("SIMPLE escalated to DESKTOP")
        decision = decision.model_copy(update={"track": "DESKTOP"})
        await _emit_track("DESKTOP")

    if decision.track == "BROWSER":
        await _emit_status("Launching browser agent (Playwright)...", "blue")

        async def emit_browser_step(n: int, msg: str) -> None:
            await _emit_step(n, msg)
            await _emit_status(f"Step {n}: {msg[:60]}", "blue")

        success = await playwright_agent.run_browser_loop(
            task=text,
            emit_step=emit_browser_step,
            emit_error=_emit_error,
        )
        if success:
            await _emit_done()
        else:
            await _emit_status("Browser task failed — check error above", "red")
        return

    if decision.track == "DESKTOP":
        if _client_ws is None:
            await _emit_error("No local client connected — cannot run vision agent")
            return

        await _emit_status("Vision agent active (Qwen-VL on AMD MI300X)...", "blue")

        async def emit_vision_step(n: int, msg: str) -> None:
            await _emit_step(n, msg)
            await _emit_status(f"Step {n}: {msg[:60]}", "blue")

        success = await vision_agent.run_vision_loop(
            task=text,
            app_context=app_context,
            send_command=_execute_command,
            request_screenshot=_request_screenshot,
            emit_step=emit_vision_step,
            emit_error=_emit_error,
        )
        if success:
            await _emit_done()
        else:
            await _emit_status("Vision task did not complete — see steps above", "red")


# ---------------------------------------------------------------------------
# WebSocket: UI endpoint
# ---------------------------------------------------------------------------

@app.websocket("/ws/ui")
async def ui_endpoint(websocket: WebSocket, token: str = Query(...)):
    global _ui_ws
    await websocket.accept()

    if not await _check_token(websocket, token):
        return

    # Reject if another UI is already connected
    if _ui_ws is not None:
        await websocket.close(code=1008, reason="Another UI session is already active")
        return

    _ui_ws = websocket
    logger.info("UI connected")
    await _emit_status("Connected to Sai V2 AMD", "green")

    try:
        while True:
            try:
                raw = await websocket.receive_json()
            except Exception:
                break

            try:
                msg = CommandMessage.model_validate(raw)
            except ValidationError as exc:
                logger.warning(f"Invalid UI message: {exc}")
                continue

            text = msg.text.strip()
            if not text:
                continue

            if _task_lock.locked():
                await _emit_error("A task is already running — please wait")
                continue

            logger.info(f"UI command: {text}")
            async with _task_lock:
                try:
                    await _process_command(text)
                except Exception as exc:
                    logger.error("Command processing error: %s\n%s", exc, traceback.format_exc())
                    await _emit_error("An internal error occurred — check server logs")

    except WebSocketDisconnect:
        logger.info("UI disconnected")
    finally:
        if _ui_ws is websocket:
            _ui_ws = None


# ---------------------------------------------------------------------------
# WebSocket: Local client endpoint
# ---------------------------------------------------------------------------

@app.websocket("/ws/client")
async def client_endpoint(websocket: WebSocket, token: str = Query(...)):
    global _client_ws, _latest_screenshot, _latest_app_context, _screenshot_event
    await websocket.accept()

    if not await _check_token(websocket, token):
        return

    if _client_ws is not None:
        await websocket.close(code=1008, reason="Another client session is already active")
        return

    _client_ws = websocket
    logger.info("Local client connected")

    try:
        while True:
            try:
                raw = await websocket.receive_json()
            except Exception:
                break

            event = raw.get("event")

            if event == "ready":
                try:
                    msg = ClientReadyMessage.model_validate(raw)
                    logger.info(f"Client ready: screen={msg.screen_width}x{msg.screen_height}")
                    await _emit_status("Local client connected", "green")
                except ValidationError as exc:
                    logger.warning(f"Invalid ready message: {exc}")

            elif event == "screen_captured":
                try:
                    msg = ScreenCapturedMessage.model_validate(raw)
                    _latest_screenshot = msg.image_base64
                    _latest_app_context = msg.app_context
                    _screenshot_event.set()
                    logger.info(
                        "Screenshot received: %sx%s | app=%s",
                        msg.width, msg.height,
                        msg.app_context.get("app_name", "?"),
                    )
                except ValidationError as exc:
                    logger.warning(f"Invalid screen_captured message: {exc}")

    except WebSocketDisconnect:
        logger.info("Local client disconnected")
    finally:
        if _client_ws is websocket:
            _client_ws = None


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------

@app.get("/")
async def root():
    return {
        "status": "ok",
        "version": "2.0.0",
        "model_stack": "Qwen on AMD MI300X via vLLM/ROCm",
        "ui_connected": _ui_ws is not None,
        "client_connected": _client_ws is not None,
    }


if __name__ == "__main__":
    import uvicorn
    host = os.getenv("SERVER_HOST", "127.0.0.1")
    port = int(os.getenv("SERVER_PORT", "8080"))
    uvicorn.run(app, host=host, port=port, log_level="info")
