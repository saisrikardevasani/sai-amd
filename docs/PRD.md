# Sai V2 — AMD Hackathon PRD
### Product Requirements Document

**Version:** 2.0  
**Date:** 2026-05-07  
**Based on:** V1 winner codebase (GodlyDonuts/sai) + AMD architecture spec

---

## 1. Overview

Sai V2 is a text-native agentic desktop co-pilot that autonomously executes natural language commands on your computer. It routes tasks across three execution tracks — single-action, Playwright browser automation, and vision-based desktop control — all powered by Qwen models running on AMD Instinct MI300X via vLLM/ROCm.

**The elevator pitch:** Same intelligence that won the Amazon Nova Hackathon. Same agent loop. Open-source models on AMD hardware instead of AWS Bedrock.

---

## 2. What We Are Building vs. What We Are Keeping

### Kept from V1 (zero architectural change)
| Component | V1 File | V2 File |
|---|---|---|
| Plan → Act → Verify agent loop | `server/main.py:run_agent_loop` | `server/vision_agent.py` |
| Cycle detection (1–6 pattern lengths) | `server/main.py:_detect_cycle` | `server/vision_agent.py` |
| Verification gate (no done=true on action step) | `server/main.py` L903 | `server/vision_agent.py` |
| Sliding window history (system + last 3 pairs) | `server/main.py:_compress_history` | `server/vision_agent.py` |
| Screenshot annotation pipeline | `server/main.py:annotate_screenshot` | `server/annotator.py` |
| Resolution-independent coordinate space [0,1000]×[0,1000] | `server/main.py` | `server/annotator.py` |
| Pydantic structured outputs | `server/main.py` models | All server modules |
| Coordinate guardrails | `server/main.py:_coords_valid` | `server/vision_agent.py` |
| Screen capture + PyAutoGUI executor | `client/wake_word.py` | `client/client.py` |
| App context (frontmost app, browser URL) | `client/wake_word.py:get_active_app_context_sync` | `client/client.py` |

### Removed from V1
| Component | Reason |
|---|---|
| Picovoice Porcupine wake word | No voice input in V2 |
| PyAudio microphone streaming | No voice input in V2 |
| ElevenLabs Scribe STT | No voice input in V2 |
| NSPanel macOS overlay | Replaced by web status panel |
| Intent interpretation model call | Text input is already clean — no STT correction needed |
| SQLite persistent memory | Descoped for hackathon; re-add post-demo |
| Critic sub-agent | Descoped for hackathon; preserve in codebase as `ENABLE_CRITIC` flag |
| Amazon Bedrock / Nova models | Replaced by Qwen on AMD MI300X |

### New in V2
| Component | Purpose |
|---|---|
| 3-way task router (SIMPLE / BROWSER / DESKTOP) | Replaces 2-way SIMPLE/ADVANCED |
| Playwright MCP browser track | Deterministic browser automation via accessibility tree |
| Web UI (HTML + WebSocket JS) | Text input + live status panel + session log |
| FastAPI WebSocket status events | Real-time step-by-step feedback to UI |
| Qwen (text) via vLLM on ROCm | Replaces Nova Lite |
| Qwen-VL (vision) via vLLM on ROCm | Replaces Nova Pro |

---

## 3. System Components

### 3.1 Server (`server/`)

#### `server/main.py` — FastAPI + WebSocket Gateway
**Responsibility:** Accept WebSocket connections from both the local client and the web UI. Orchestrate task routing and delegate to the appropriate execution track.

**Endpoints:**
- `GET /` → health check JSON
- `WS /ws/client` → local Python client (screen capture, command execution)
- `WS /ws/ui` → web browser (text commands in, status events out)

**WebSocket message protocol:**

Inbound from UI:
```json
{ "type": "command", "text": "Turn off data sharing on Twitter" }
```

Outbound to UI:
```json
{ "type": "status", "message": "Routing task...", "color": "yellow" }
{ "type": "step", "n": 1, "message": "Navigated to twitter.com/settings" }
{ "type": "done", "message": "Task complete" }
{ "type": "error", "message": "Cycle detected — recovering" }
```

Inbound from client:
```json
{ "type": "screenshot", "data": "<base64>", "app": "Twitter", "url": "https://twitter.com/settings" }
```

Outbound to client:
```json
{ "type": "capture_screen" }
{ "type": "execute", "command": "click", "x": 450, "y": 320 }
{ "type": "execute", "command": "type", "text": "hello" }
{ "type": "execute", "command": "hotkey", "keys": ["cmd", "t"] }
{ "type": "execute", "command": "open_url", "url": "https://twitter.com" }
{ "type": "execute", "command": "scroll", "amount": 3 }
```

**Core flow:**
1. Receive command text from UI WebSocket
2. Broadcast `status: "Routing task..."` to UI
3. Call `router.classify(text, app_context)` → SIMPLE | BROWSER | DESKTOP
4. Delegate to appropriate agent
5. Stream step events to UI as agent progresses
6. Send `done` or `error` event

---

#### `server/router.py` — 3-Way Task Classifier
**Responsibility:** Classify every command into one of three tracks using Qwen text model.

**Pydantic model:**
```python
class RoutingDecision(BaseModel):
    track: Literal["SIMPLE", "BROWSER", "DESKTOP"]
    reasoning: str  # one sentence, used for debug logging only
```

**Classification rules (encoded in system prompt):**
- `SIMPLE` — single atomic OS action: open app, press hotkey, open URL directly, adjust system setting via hotkey
- `BROWSER` — any task involving a website: navigate, fill form, toggle setting on web page, scrape content, search
- `DESKTOP` — native application interaction: code editor, Finder, desktop GUI, non-browser OS UI

**Implementation notes:**
- Temperature 0.0 for deterministic routing
- Max tokens: 50 (routing only needs short output)
- Include app context (frontmost app + URL) to disambiguate edge cases
- Fallback to DESKTOP if Qwen returns invalid JSON

---

#### `server/executor.py` — Simple Command Executor
**Responsibility:** Handle SIMPLE track. Generate a single PyAutoGUI command from the natural language task.

**Pydantic model:**
```python
class SimpleAction(BaseModel):
    command: Literal["click", "type", "hotkey", "open_url", "open_app", "scroll"]
    x: Optional[int] = None
    y: Optional[int] = None
    text: Optional[str] = None
    keys: Optional[list[str]] = None
    url: Optional[str] = None
    app_name: Optional[str] = None
```

**Implementation notes:**
- Single Qwen call, structured output
- No screenshot needed — pure text → action
- Send execute command to client, await acknowledgment
- Target latency: <500ms end-to-end

---

#### `server/playwright_agent.py` — Playwright MCP Browser Agent
**Responsibility:** Handle BROWSER track. Loop over Playwright MCP tool calls until task complete.

**MCP tools used:**
- `browser_navigate(url)` — navigate to URL
- `browser_snapshot()` → structured accessibility tree text
- `browser_click(element_label)` — click by aria label / text
- `browser_type(element_label, text)` — fill input
- `browser_take_screenshot()` → base64 image (fallback only)
- `browser_evaluate(js)` — run JavaScript when needed

**Loop logic:**
```
1. Get initial browser snapshot
2. Loop (max 20 iterations):
   a. Send to Qwen: task + snapshot + step history
   b. Parse MCP tool call from response
   c. If tool call is "done" → break
   d. Execute tool via Playwright MCP
   e. Get new snapshot
   f. Emit step event to UI
3. Emit done event
```

**Pydantic model:**
```python
class PlaywrightAction(BaseModel):
    tool: Literal["navigate", "click", "type", "snapshot", "evaluate", "done"]
    args: dict[str, Any]
    reasoning: str
```

**Cycle detection:** Same `_detect_cycle` logic as vision agent — if same sequence of tool calls repeats 3× → bail with error.

**Key advantage over V1:** No vision model calls. Qwen reads accessibility tree as structured text — deterministic, faster, cheaper.

---

#### `server/vision_agent.py` — Vision Agent Loop (Desktop Track)
**Responsibility:** Handle DESKTOP track. Port of V1's `run_agent_loop` with Nova Pro replaced by Qwen-VL.

**Pydantic models (identical to V1):**
```python
class AgentAction(BaseModel):
    command: Literal["click", "type", "scroll", "hotkey", "open_url", "done"]
    x: Optional[int] = None          # [0, 1000] normalized
    y: Optional[int] = None          # [0, 1000] normalized
    text: Optional[str] = None
    keys: Optional[list[str]] = None
    url: Optional[str] = None
    explanation: str                  # agent's reasoning (required)
    done: bool = False
```

**Loop (max 25 steps):**
```
1. Request screenshot from client
2. Annotate screenshot (rulers + crosshair)
3. Send to Qwen-VL: annotated image + task + sliding window history
4. Parse AgentAction
5. Validate coordinates (guardrail: reject if x/y outside [0,1000])
6. Verify done=False when action is non-null (verification gate)
7. Run cycle detection on action signatures
8. Emit step event to UI
9. Send execute command to client
10. Wait ACTION_SETTLE_TIME (2.0s)
11. If done=True → break
```

**Guardrails (all preserved from V1):**
- `_coords_valid()` — rejects coordinates outside [0,1000]×[0,1000]
- `_detect_cycle()` — checks patterns of length 1–6, injects corrective prompt on match
- Hard bail after 3× cycle repetition
- Verification gate: cannot set `done=True` on same step as a non-null action
- `HISTORY_RECENT_KEEP_PAIRS = 3` — sliding window keeps system prompt + last 3 exchanges

---

#### `server/annotator.py` — Screenshot Annotation Pipeline
**Responsibility:** Port of V1's `annotate_screenshot`. Unchanged logic.

**Pipeline:**
1. Accept raw base64 screenshot from client
2. Decode → PIL Image
3. LANCZOS downsample to 1440×900 logical canvas
4. Draw red tick marks at `[200, 400, 600, 800, 1000]` on top and left edges
5. Draw lime-green crosshair at last click position (passed as parameter)
6. Return annotated image as base64

**Coordinate mapping:**
- Agent works in [0,1000]×[0,1000] normalized space
- Client maps back to actual screen pixels at execution time
- Formula: `screen_x = (norm_x / 1000) * screen_width`

---

#### `server/models.py` — Shared Pydantic Models
All shared data models in one place:
```python
RoutingDecision, SimpleAction, AgentAction, PlaywrightAction
StatusEvent, StepEvent, DoneEvent, ErrorEvent  # WebSocket message types
ClientCommand  # commands sent to local client
```

---

#### `server/qwen_client.py` — Qwen API Client
**Responsibility:** Thin wrapper around vLLM OpenAI-compatible API for Qwen on AMD.

```python
class QwenClient:
    def __init__(self, base_url: str, text_model: str, vision_model: str)
    
    async def complete(self, messages, response_model, temperature=0.0) -> BaseModel
    async def complete_vision(self, messages, image_b64, response_model) -> BaseModel
```

**Config (from .env):**
```
QWEN_BASE_URL=http://<amd-cloud-ip>:8000/v1
QWEN_API_KEY=token-abc123
QWEN_TEXT_MODEL=Qwen/Qwen2.5-72B-Instruct
QWEN_VISION_MODEL=Qwen/Qwen2-VL-72B-Instruct
```

**Notes:**
- Uses OpenAI-compatible client (vLLM serves this interface)
- Structured outputs via `response_format` or prompt-level JSON enforcement
- Async throughout — no blocking calls on event loop

---

### 3.2 Client (`client/`)

#### `client/client.py` — Local Execution Agent
**Responsibility:** Port of V1's `wake_word.py` minus voice pipeline. Handles screen capture, app context, and command execution.

**Removed from V1:**
- `WakeWordDetector` class (Picovoice)
- `ActivityOverlay` class (NSPanel)
- `receive_audio_from_websocket` / `stream_audio_to_websocket`
- PyAudio imports

**Kept from V1 (direct port):**
- `capture_screen_sync()` — screencapture + PIL LANCZOS to 1440×900
- `get_active_app_context_sync()` — frontmost app + browser URL via AppleScript
- `perform_click_sync(x, y)` — normalized → screen pixel → PyAutoGUI click
- `perform_type_sync(text)` — clipboard paste fallback for long strings
- `perform_scroll_sync(amount)` — PyAutoGUI scroll
- `perform_hotkey_sync(keys)` — PyAutoGUI hotkey
- `perform_open_url_sync(url)` — subprocess open
- `_get_logical_screen_size()` — dynamic screen resolution
- `_poll_until(condition, timeout)` — deterministic UI-ready checks
- `_coords_valid()` — client-side coordinate guard (defense in depth)

**New in V2:**
- Simple WebSocket client loop (no asyncio complexity from wake word)
- On connect: send `{ "type": "ready", "screen_size": [w, h] }`
- Message dispatch: `capture_screen` → capture + send screenshot; `execute` → dispatch to perform_* functions

**WebSocket reconnection:** Exponential backoff with jitter, max 30s between retries.

---

#### `client/playwright_client.py` — Playwright MCP Subprocess Manager
**Responsibility:** Spawn and communicate with the Playwright MCP server process. Translate MCP tool calls from the server into actual browser actions.

**Implementation:**
- Spawn `npx @playwright/mcp@latest` as subprocess
- Communicate via stdin/stdout JSON-RPC (MCP protocol)
- Expose async methods: `navigate`, `snapshot`, `click`, `type`, `evaluate`, `screenshot`
- The server's `playwright_agent.py` calls these methods; this client handles the actual MCP protocol

**Alternative implementation (simpler for hackathon):**
- Run Playwright Python directly (no MCP subprocess)
- `playwright_agent.py` uses `playwright.async_api` directly
- Use `page.accessibility.snapshot()` for tree, `page.click()` for actions
- Skip MCP subprocess overhead

**Decision:** Use Playwright Python directly for hackathon. The architecture doc says "Playwright MCP" but direct Playwright Python is equivalent and simpler. Can add MCP layer post-demo.

---

### 3.3 Web UI (`ui/`)

#### `ui/index.html` — Single Page App
**Layout:**
```
┌─────────────────────────────────────────────────┐
│  Sai — AMD Edition                    ● [status] │
├─────────────────────────────────────────────────┤
│  [Track badge]  [current command text]           │
├─────────────────────────────────────────────────┤
│  Step log (scrollable):                         │
│    ✓ Step 1 — ...                               │
│    ✓ Step 2 — ...                               │
│    ⟳ Step 3 — ...                               │
├─────────────────────────────────────────────────┤
│  [ Enter a command...                      → ]  │
└─────────────────────────────────────────────────┘
```

**Status indicator colors:**
- 🟡 Yellow `#f59e0b` — routing / planning
- 🔵 Blue `#0ea5e9` — executing step
- 🟢 Green `#10b981` — task complete
- 🔴 Red `#ef4444` — cycle detected / error

#### `ui/app.js` — WebSocket Client
**State machine:**
```
IDLE → ROUTING → EXECUTING → DONE / ERROR → IDLE
```

**WebSocket handling:**
- Connect to `ws://localhost:8080/ws/ui` on page load
- Reconnect with exponential backoff on disconnect
- On `status` event → update status indicator + color
- On `step` event → append to step log, scroll to bottom
- On `done` event → green indicator, enable input
- On `error` event → red indicator, show error, enable input

**Input:** Submit on Enter key or click → send `{ "type": "command", "text": "..." }` → disable input while running.

**No framework dependencies.** Vanilla JS only. Single HTML file.

---

## 4. Data Flow

### SIMPLE track (target: <500ms)
```
User types → UI WS → Server → Router (Qwen, ~150ms) → Executor (Qwen, ~200ms)
→ Client WS → PyAutoGUI → Done event → UI
```

### BROWSER track (target: 1–3s per step)
```
User types → UI WS → Server → Router → Playwright Agent loop:
  [Qwen reads accessibility tree → tool call → Playwright action → new snapshot]
  × N steps → Done event → UI
```

### DESKTOP track (target: 2–4s per step)
```
User types → UI WS → Server → Router → Vision Agent loop:
  [capture_screen → annotate → Qwen-VL → AgentAction → execute → wait 2s]
  × N steps (max 25) → Done event → UI
```

---

## 5. File Structure

```
sai-amd/
├── server/
│   ├── main.py               # FastAPI + WebSocket gateway
│   ├── router.py             # 3-way task classifier
│   ├── executor.py           # SIMPLE track handler
│   ├── playwright_agent.py   # BROWSER track handler
│   ├── vision_agent.py       # DESKTOP track handler (port from V1)
│   ├── annotator.py          # Screenshot annotation pipeline (port from V1)
│   ├── qwen_client.py        # Qwen API wrapper (vLLM/OpenAI-compat)
│   ├── models.py             # Shared Pydantic models
│   ├── requirements.txt
│   └── .env.example
├── client/
│   ├── client.py             # Screen capture + PyAutoGUI executor
│   ├── playwright_client.py  # Playwright browser control
│   ├── requirements.txt
│   └── .env.example
├── ui/
│   ├── index.html            # Status panel + text input
│   └── app.js                # WebSocket client state machine
├── setup.sh                  # One-shot setup script
└── README.md
```

---

## 6. Environment Variables

### Server `.env`
```
# AMD Cloud — Qwen via vLLM
QWEN_BASE_URL=http://<amd-instance>:8000/v1
QWEN_API_KEY=token-abc123
QWEN_TEXT_MODEL=Qwen/Qwen2.5-72B-Instruct
QWEN_VISION_MODEL=Qwen/Qwen2-VL-72B-Instruct

# Agent tuning
MAX_AGENT_STEPS=25
ACTION_SETTLE_TIME=2.0
HISTORY_RECENT_KEEP_PAIRS=3
ENABLE_CRITIC=false

# Server
SERVER_HOST=0.0.0.0
SERVER_PORT=8080
```

### Client `.env`
```
SERVER_URL=ws://localhost:8080/ws/client
```

---

## 7. Dependencies

### Server `requirements.txt`
```
fastapi>=0.111.0
uvicorn[standard]>=0.29.0
openai>=1.30.0          # OpenAI-compat client for vLLM
pydantic>=2.7.0
pillow>=10.3.0
python-dotenv>=1.0.1
playwright>=1.44.0      # For BROWSER track (Python direct, not MCP subprocess)
websockets>=12.0
```

### Client `requirements.txt`
```
websockets>=12.0
pyautogui>=0.9.54
pillow>=10.3.0
python-dotenv>=1.0.1
playwright>=1.44.0
```

---

## 8. Build Tasks — Ordered by Priority

### Phase 1 — Core Infrastructure (do first)
| Task | File | Effort | Notes |
|---|---|---|---|
| Qwen client wrapper | `server/qwen_client.py` | Small | OpenAI-compat, async, structured output |
| Shared Pydantic models | `server/models.py` | Small | Port from V1 + new WebSocket message types |
| FastAPI skeleton + dual WS | `server/main.py` | Medium | `/ws/ui` + `/ws/client` endpoints |
| Client WebSocket loop | `client/client.py` | Medium | Port from V1, strip voice pipeline |

### Phase 2 — Agent Tracks
| Task | File | Effort | Notes |
|---|---|---|---|
| Screenshot annotator | `server/annotator.py` | Small | Direct port from V1 `annotate_screenshot` |
| Vision agent loop | `server/vision_agent.py` | Medium | Direct port from V1 `run_agent_loop`, swap Nova → Qwen-VL |
| 3-way router | `server/router.py` | Small | New — Qwen classify, Pydantic output |
| Simple executor | `server/executor.py` | Small | Port from V1 simple branch |
| Playwright browser agent | `server/playwright_agent.py` | Medium | New — accessibility tree loop |
| Playwright client | `client/playwright_client.py` | Small | Python Playwright async wrapper |

### Phase 3 — Web UI
| Task | File | Effort | Notes |
|---|---|---|---|
| Status panel HTML | `ui/index.html` | Small | Dark theme, step log, text input |
| WebSocket JS client | `ui/app.js` | Small | State machine, reconnect, color updates |

### Phase 4 — Polish
| Task | File | Effort | Notes |
|---|---|---|---|
| Setup script | `setup.sh` | Small | venv, pip install, .env copy |
| README | `README.md` | Small | Demo instructions, architecture diagram |
| Error handling hardening | All server files | Medium | Connection drops, model timeouts |
| Playwright install | `setup.sh` | Tiny | `playwright install chromium` |

---

## 9. V1 Code Reuse Map

This table shows exactly which V1 functions to copy and where they land in V2:

| V1 Location | V1 Function | V2 Location | Change? |
|---|---|---|---|
| `server/main.py:annotate_screenshot` | Screenshot annotation | `server/annotator.py` | None — direct port |
| `server/main.py:run_agent_loop` | Vision loop | `server/vision_agent.py` | Swap model client only |
| `server/main.py:_detect_cycle` | Cycle detection | `server/vision_agent.py` | None — direct port |
| `server/main.py:_coords_valid` | Coordinate guard | `server/vision_agent.py` + `client/client.py` | None |
| `server/main.py:_compress_history` | Sliding window | `server/vision_agent.py` | None — direct port |
| `server/main.py:AgentAction` | Action Pydantic model | `server/models.py` | None |
| `server/main.py:SimpleAction` | Simple action model | `server/models.py` | None |
| `server/main.py:RoutingDecision` | Routing model | `server/models.py` | Add `BROWSER` track |
| `client/wake_word.py:capture_screen_sync` | Screen capture | `client/client.py` | None — direct port |
| `client/wake_word.py:get_active_app_context_sync` | App context | `client/client.py` | None |
| `client/wake_word.py:perform_click_sync` | Click execution | `client/client.py` | None |
| `client/wake_word.py:perform_type_sync` | Type execution | `client/client.py` | None |
| `client/wake_word.py:perform_scroll_sync` | Scroll execution | `client/client.py` | None |
| `client/wake_word.py:perform_hotkey_sync` | Hotkey execution | `client/client.py` | None |
| `client/wake_word.py:perform_open_url_sync` | URL open | `client/client.py` | None |
| `client/wake_word.py:_get_logical_screen_size` | Screen size | `client/client.py` | None |
| `client/wake_word.py:_poll_until` | UI wait helper | `client/client.py` | None |

---

## 10. Risk Register

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Qwen-VL coordinate accuracy worse than Nova Pro | Medium | High | Tune system prompt; add explicit ruler reference instructions |
| AMD vLLM endpoint not accessible during demo | Low | Critical | Keep OpenRouter fallback (`QWEN_FALLBACK_URL`) |
| Playwright accessibility tree too large for Qwen context | Medium | Medium | Truncate snapshot to visible viewport only |
| Playwright MCP subprocess adds latency | N/A | N/A | Using Python Playwright directly — no subprocess |
| WebSocket drops mid-agent-loop | Low | Medium | Client reconnect + server session recovery |
| `browser_snapshot` not available in some browsers | Low | Low | Fall back to screenshot + Qwen-VL for BROWSER track |
| Qwen structured output fails JSON parse | Medium | Low | Retry with explicit format reminder in prompt |

---

## 11. Demo Script

**Command 1 — SIMPLE track:**
> "Open Spotify"

Expected: Spotlight → types "Spotify" → launches. Under 1 second.

**Command 2 — BROWSER track:**
> "Go to twitter.com settings and turn off data sharing"

Expected: Playwright navigates → reads accessibility tree → clicks through privacy settings. 3–8 steps, ~5–15 seconds.

**Command 3 — DESKTOP track:**
> "Open VS Code and create a new file called hello.py"

Expected: Vision agent opens VS Code → File menu → New File → types filename. 4–6 steps.

**Command 4 — BROWSER track (complexity demo):**
> "Search for AMD Instinct MI300X on Google and open the first result"

Expected: Playwright navigates → fills search → clicks first result. 3 steps.

---

## 12. Out of Scope (Hackathon)

- SQLite persistent memory (V1 had this — descoped)
- Critic sub-agent (V1 had this — descoped, flag preserved)
- Multi-user sessions
- Authentication on WebSocket endpoints
- Logging / observability beyond `print` statements
- Windows/Linux compatibility (macOS only for demo)
- Qwen fine-tuning
- Mobile support
