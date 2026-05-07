"""
Sai V2 AMD — Local Client
Screen capture + PyAutoGUI command executor.
Ported from V1 wake_word.py — voice pipeline removed, NSPanel removed.
All execution primitives preserved exactly from V1.
"""
import asyncio
import base64
import io
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from typing import Callable, Tuple

import pyautogui
import websockets
from dotenv import load_dotenv
from PIL import Image

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("sai.client")

SERVER_URL = os.getenv("SERVER_URL", "ws://localhost:8080/ws/client")
RECONNECT_BASE_DELAY = 1.0
RECONNECT_MAX_DELAY = 30.0

# ---------------------------------------------------------------------------
# Optional macOS-only imports
# ---------------------------------------------------------------------------

_HAS_QUARTZ = False
try:
    if sys.platform == "darwin":
        import Quartz
        _HAS_QUARTZ = True
except ImportError:
    pass

NSScreen = None
try:
    if sys.platform == "darwin":
        from AppKit import NSScreen
except Exception:
    pass

# ---------------------------------------------------------------------------
# Dynamic screen resolution
# ---------------------------------------------------------------------------

def _get_logical_screen_size() -> Tuple[int, int]:
    """
    Return the primary screen's logical dimensions (points, not Retina pixels).
    Priority: NSScreen.mainScreen().frame() → pyautogui.size()
    """
    try:
        if sys.platform == "darwin" and NSScreen is not None:
            frame = NSScreen.mainScreen().frame()
            w = int(frame.size.width)
            h = int(frame.size.height)
            if w > 0 and h > 0:
                return w, h
    except Exception as exc:
        logger.warning(f"NSScreen query failed: {exc}")
    return pyautogui.size()


# ---------------------------------------------------------------------------
# Accessibility helpers — deterministic UI-ready checks (from V1)
# ---------------------------------------------------------------------------

def _poll_until(condition: Callable[[], bool], timeout: float, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if condition():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


def _spotlight_window_visible() -> bool:
    if _HAS_QUARTZ:
        try:
            windows = Quartz.CGWindowListCopyWindowInfo(
                Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
                Quartz.kCGNullWindowID,
            )
            for win in windows:
                owner = win.get("kCGWindowOwnerName", "")
                name = win.get("kCGWindowName", "")
                if "Spotlight" in owner or "Spotlight" in name:
                    return True
            return False
        except Exception as exc:
            logger.debug(f"Quartz window check failed: {exc}")

    script = (
        'tell application "System Events"\n'
        '    try\n'
        '        tell process "Spotlight"\n'
        '            return visible\n'
        '        end tell\n'
        '    on error\n'
        '        return false\n'
        '    end try\n'
        'end tell'
    )
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=2)
        return r.stdout.strip() == "true"
    except Exception:
        return False


def _get_clipboard_text() -> str:
    try:
        r = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=2)
        return r.stdout
    except Exception:
        return ""


def _clipboard_contains(expected: str, timeout: float = 1.5) -> bool:
    return _poll_until(lambda: _get_clipboard_text() == expected, timeout=timeout, interval=0.02)


# ---------------------------------------------------------------------------
# Screen capture
# ---------------------------------------------------------------------------

def capture_screen_sync() -> dict:
    """
    Capture screen via macOS screencapture, LANCZOS-downsample to logical resolution.
    Returns dict with image_base64, width, height.
    Uses mkstemp for an atomic, unique temp path to prevent TOCTOU races.
    """
    canvas_w, canvas_h = _get_logical_screen_size()
    fd, file_path = tempfile.mkstemp(suffix=".png", prefix="sai_capture_")
    os.close(fd)

    try:
        subprocess.run(["screencapture", "-x", "-C", file_path], check=True)
        with Image.open(file_path) as img:
            native_w, native_h = img.size
            resized = img.resize((canvas_w, canvas_h), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            resized.convert("RGB").save(buf, format="JPEG", quality=85)
            b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
        logger.info("Captured: native=%sx%s → canvas=%sx%s", native_w, native_h, canvas_w, canvas_h)
        return {"image_base64": b64, "width": canvas_w, "height": canvas_h}
    except Exception as exc:
        logger.error(f"Screen capture failed: {exc}")
        return {"error": str(exc)}
    finally:
        try:
            os.unlink(file_path)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# OS action primitives (all ported directly from V1)
# ---------------------------------------------------------------------------

def perform_click_sync(x: int, y: int) -> None:
    """Click at normalized [0,1000] coordinates mapped to actual screen pixels."""
    nx = max(0.0, min(1000.0, float(x)))
    ny = max(0.0, min(1000.0, float(y)))
    if nx != float(x) or ny != float(y):
        logger.warning("Click clamped (%s,%s) → (%s,%s)", x, y, nx, ny)
    screen_w, screen_h = pyautogui.size()
    click_x = int(round((nx / 1000.0) * (screen_w - 1)))
    click_y = int(round((ny / 1000.0) * (screen_h - 1)))
    logger.info("CLICK: norm=(%s,%s) → pixel=(%s,%s) | screen=%sx%s", x, y, click_x, click_y, screen_w, screen_h)
    pyautogui.moveTo(click_x, click_y, duration=0.1)
    pyautogui.click()


def perform_scroll_sync(amount: int) -> None:
    pyautogui.scroll(amount)


def perform_type_sync(text: str) -> None:
    """Open Spotlight, clear, type app name, launch. Replaces fixed sleeps with deterministic checks."""
    pyautogui.keyDown("command")
    time.sleep(0.02)
    pyautogui.press("space")
    time.sleep(0.02)
    pyautogui.keyUp("command")

    ready = _poll_until(_spotlight_window_visible, timeout=3.0, interval=0.05)
    if not ready:
        logger.warning("Spotlight window not detected within 3s — proceeding anyway")

    pyautogui.hotkey("command", "a")
    pyautogui.press("backspace")
    pyautogui.write(text, interval=0.04)
    time.sleep(0.4)
    pyautogui.press("enter")
    time.sleep(0.1)
    pyautogui.press("enter")


def perform_keyboard_type_sync(text: str) -> None:
    """Type text via clipboard paste — deterministic clipboard readiness check."""
    subprocess.run(["pbcopy"], input=text.encode("utf-8"), capture_output=True)
    ready = _clipboard_contains(text, timeout=1.5)
    if not ready:
        logger.warning("Clipboard readiness check timed out — pasting anyway")
    pyautogui.hotkey("command", "v")


def perform_hotkey_sync(keys: list) -> None:
    pyautogui.hotkey(*keys)


def _detect_active_browser() -> str:
    try:
        r = subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to return name of first application process whose frontmost is true'],
            capture_output=True, text=True, timeout=3,
        )
        app = r.stdout.strip()
        if app in {"Google Chrome", "Chromium", "Safari", "Arc", "Firefox",
                   "Microsoft Edge", "Brave Browser", "Opera", "Vivaldi"}:
            return app
    except Exception:
        pass
    return ""


def _validate_url(url: str) -> str:
    """
    Strictly validate a URL before passing to subprocess.
    Raises ValueError for any non-http/https scheme, credentials, or unusually long URLs.
    """
    from urllib.parse import urlparse
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Rejected non-http URL scheme: {parsed.scheme!r}")
    if parsed.username or parsed.password:
        raise ValueError("URL must not contain credentials")
    if len(url) > 2048:
        raise ValueError("URL exceeds maximum length of 2048 characters")
    return url


def perform_open_url_sync(url: str) -> None:
    try:
        safe_url = _validate_url(url)
    except ValueError as exc:
        logger.error(f"URL rejected: {exc}")
        return
    browser = _detect_active_browser()
    if browser:
        logger.info(f"Opening {safe_url} in {browser}")
        subprocess.run(["open", "-a", browser, safe_url])
    else:
        logger.info(f"Opening {safe_url} in default browser")
        subprocess.run(["open", safe_url])


# ---------------------------------------------------------------------------
# App context
# ---------------------------------------------------------------------------

def get_active_app_context_sync() -> dict:
    """Get frontmost app name and browser tab info via AppleScript."""
    ctx: dict = {"app_name": "", "bundle_id": "", "tab_url": "", "tab_title": ""}
    try:
        r = subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to set frontApp to name of first application '
             'process whose frontmost is true\nreturn frontApp'],
            capture_output=True, text=True, timeout=3,
        )
        app_name = r.stdout.strip()
        ctx["app_name"] = app_name

        url_script = title_script = None
        if app_name in ("Google Chrome", "Chromium"):
            url_script = 'tell application "Google Chrome" to return URL of active tab of front window'
            title_script = 'tell application "Google Chrome" to return title of active tab of front window'
        elif app_name == "Safari":
            url_script = 'tell application "Safari" to return URL of front document'
            title_script = 'tell application "Safari" to return name of front document'
        elif app_name == "Arc":
            url_script = 'tell application "Arc" to return URL of active tab of front window'
            title_script = 'tell application "Arc" to return title of active tab of front window'

        if url_script:
            ctx["tab_url"] = subprocess.run(
                ["osascript", "-e", url_script], capture_output=True, text=True, timeout=3
            ).stdout.strip()
        if title_script:
            ctx["tab_title"] = subprocess.run(
                ["osascript", "-e", title_script], capture_output=True, text=True, timeout=3
            ).stdout.strip()
    except Exception as exc:
        logger.warning(f"App context failed: {exc}")
    return ctx


# ---------------------------------------------------------------------------
# Command dispatcher
# ---------------------------------------------------------------------------

async def _dispatch_command(data: dict, loop: asyncio.AbstractEventLoop) -> None:
    """Execute a server command in the thread pool so the event loop stays unblocked."""
    command = data.get("command")

    if command == "capture_screen":
        return  # handled by the screenshot path in the main loop

    elif command == "click":
        x, y = data.get("x"), data.get("y")
        if x is not None and y is not None:
            await loop.run_in_executor(None, perform_click_sync, int(x), int(y))
        else:
            logger.warning(f"Click missing x/y: {data}")

    elif command == "type_text":
        text = data.get("text", "")
        await loop.run_in_executor(None, perform_type_sync, text)

    elif command == "keyboard_type":
        text = data.get("text", "")
        await loop.run_in_executor(None, perform_keyboard_type_sync, text)

    elif command == "open_url":
        url = data.get("url", "")
        await loop.run_in_executor(None, perform_open_url_sync, url)

    elif command == "press_hotkey":
        keys = data.get("keys", [])
        if keys:
            await loop.run_in_executor(None, perform_hotkey_sync, keys)

    elif command == "scroll":
        amount = int(data.get("amount", -10))
        await loop.run_in_executor(None, perform_scroll_sync, amount)

    else:
        logger.warning(f"Unknown command: {command}")


# ---------------------------------------------------------------------------
# WebSocket session
# ---------------------------------------------------------------------------

async def _run_session() -> None:
    loop = asyncio.get_running_loop()
    screen_w, screen_h = _get_logical_screen_size()

    logger.info(f"Connecting to {SERVER_URL}...")
    async with websockets.connect(SERVER_URL, ping_interval=20, ping_timeout=20) as ws:
        # Announce client capabilities
        await ws.send(json.dumps({
            "event": "ready",
            "screen_width": screen_w,
            "screen_height": screen_h,
        }))
        logger.info(f"Connected. Screen: {screen_w}x{screen_h}")

        async for raw_message in ws:
            if isinstance(raw_message, bytes):
                continue
            try:
                data = json.loads(raw_message)
            except json.JSONDecodeError:
                logger.warning(f"Non-JSON from server: {str(raw_message)[:100]}")
                continue

            logger.info(f"Server command: {data.get('command', data)}")
            command = data.get("command")

            if command == "capture_screen":
                # Capture + app context, send back in one message
                result = await loop.run_in_executor(None, capture_screen_sync)
                ctx = await loop.run_in_executor(None, get_active_app_context_sync)
                if "error" in result:
                    logger.error(f"Capture failed: {result['error']}")
                    continue
                await ws.send(json.dumps({
                    "event": "screen_captured",
                    "image_base64": result["image_base64"],
                    "width": result["width"],
                    "height": result["height"],
                    "app_context": ctx,
                }))
            else:
                await _dispatch_command(data, loop)


# ---------------------------------------------------------------------------
# Main with exponential backoff reconnection
# ---------------------------------------------------------------------------

async def main() -> None:
    delay = RECONNECT_BASE_DELAY
    logger.info("Sai V2 AMD client starting...")

    while True:
        try:
            await _run_session()
            delay = RECONNECT_BASE_DELAY
        except (websockets.ConnectionClosed, ConnectionRefusedError, OSError) as exc:
            logger.warning(f"Connection lost: {exc} — reconnecting in {delay:.1f}s")
        except Exception as exc:
            logger.error(f"Session error: {exc}")
            logger.error(traceback.format_exc())

        await asyncio.sleep(delay)
        delay = min(delay * 2 + (hash(time.time()) % 3), RECONNECT_MAX_DELAY)


if __name__ == "__main__":
    def _handle_sigint(signum, frame):
        logger.info("Shutting down...")
        sys.exit(0)

    signal.signal(signal.SIGINT, _handle_sigint)
    asyncio.run(main())
