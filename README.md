# Sai V2 — AMD Hackathon Edition

> **Status: 🚧 In Active Development** — V2 was built for the AMD Instinct MI300X Hackathon and is being continued. The AMD endpoint and full demo flow are not always live; OpenRouter fallback is available for offline development.

> *"Navigate to Twitter privacy settings and turn off data sharing."*
> Sai reads your command, routes it to the right execution track, and executes autonomously.

**Built on:** [Sai V1](https://github.com/GodlyDonuts/sai) (winner, Amazon Nova AI Hackathon)  
**Upgraded for:** AMD Instinct MI300X · Qwen on vLLM/ROCm · Playwright MCP · Web UI

---

## What's implemented today

- **FastAPI server** — dual WebSocket gateway (`/ws/ui` for browser, `/ws/client` for local Python client)
- **3-way task router** — Qwen classifies each command into SIMPLE / BROWSER / DESKTOP
- **SIMPLE track** — executor for single OS actions (open app, hotkey, open URL) via PyAutoGUI instructions
- **BROWSER track** — Playwright browser agent using accessibility tree navigation (no vision, fast — 1–3s/step vs 12–16s in V1)
- **DESKTOP track** — Qwen-VL vision agent: Plan → Act → Verify loop with annotated screenshots (rulers + crosshair)
- **Web UI** — HTML/JS status panel with WebSocket state machine and live task feed
- **Python local client** — screen capture, AppleScript app context, PyAutoGUI executor
- **PRD + architecture docs** — full product spec and component diagram in `docs/`

## In progress / next milestones

- Demo command stability across AMD endpoint availability windows
- AMD MI300X endpoint robustness and error recovery
- Fallback path testing (OpenRouter) for offline demo
- Model latency benchmarks: Qwen2.5-72B vs Qwen2-VL-72B on MI300X
- Voice input re-integration (port V1 Picovoice + ElevenLabs pipeline)

---

## What's New in V2

| | V1 (Amazon Nova) | V2 (AMD) |
|---|---|---|
| Input | Voice (Picovoice + ElevenLabs) | Text via Web UI |
| Vision Model | Amazon Nova Pro | **Qwen-VL on AMD MI300X** |
| Routing | Nova Lite (2-way) | **Qwen (3-way: SIMPLE/BROWSER/DESKTOP)** |
| Browser Tasks | Vision loop (slow) | **Playwright accessibility tree (fast)** |
| Status Feedback | NSPanel (macOS overlay) | **Live WebSocket Web UI** |

---

## Architecture

```
Web UI (Browser)
  └── WebSocket /ws/ui
        └── FastAPI Server (AMD Cloud)
              ├── 3-Way Router (Qwen)
              │     ├── SIMPLE  → Executor → PyAutoGUI action
              │     ├── BROWSER → Playwright Agent → Browser automation
              │     └── DESKTOP → Vision Agent (Qwen-VL) → Screenshot loop
              └── WebSocket /ws/client
                    └── Local Client (Python)
                          ├── Screen capture (screencapture + PIL)
                          ├── App context (AppleScript)
                          └── PyAutoGUI executor
```

### Three-Way Task Routing

| Track | What it handles | Speed |
|---|---|---|
| **SIMPLE** | Single OS action: open app, hotkey, open URL | ~400ms |
| **BROWSER** | Web tasks via Playwright accessibility tree — no vision | ~1–3s/step |
| **DESKTOP** | Native app UI — Qwen-VL Plan→Act→Verify vision loop | ~3–5s/step |

The BROWSER track is the key upgrade: Twitter privacy settings in 1–2s vs 12–16s in V1.

---

## Setup

```bash
bash setup.sh
```

This creates virtualenvs, installs dependencies, installs Playwright Chromium, and copies `.env` files.

### Fill in your AMD endpoint

```bash
# server/.env
QWEN_BASE_URL=http://<amd-instance-ip>:8000/v1
QWEN_API_KEY=token-abc123
QWEN_TEXT_MODEL=Qwen/Qwen2.5-72B-Instruct
QWEN_VISION_MODEL=Qwen/Qwen2-VL-72B-Instruct
```

**Optional fallback** (OpenRouter) if the AMD endpoint is unavailable during demo:
```bash
FALLBACK_BASE_URL=https://openrouter.ai/api/v1
FALLBACK_API_KEY=your_key
```

### macOS Permissions

Grant to your terminal app in **System Settings → Privacy & Security**:
- **Accessibility** — required for PyAutoGUI clicks/keyboard
- **Screen Recording** — required for screencapture

---

## Running

```bash
# Terminal 1 — server (on AMD Cloud or locally)
cd server && venv/bin/uvicorn main:app --host 0.0.0.0 --port 8080

# Terminal 2 — local client (your Mac)
cd client && venv/bin/python client.py

# Open the UI
open ui/index.html
```

---

## Demo Commands

| Command | Track | What happens |
|---|---|---|
| *"Open Spotify"* | SIMPLE | Spotlight → types "Spotify" → launches |
| *"Go to google.com"* | SIMPLE | Opens URL in default browser |
| *"Search AMD Instinct on Google"* | BROWSER | Playwright navigates → fills search → hits Enter |
| *"Turn off data sharing on Twitter"* | BROWSER | Playwright navigates Settings → finds toggle → clicks off |
| *"Open VS Code and create hello.py"* | DESKTOP | Vision agent: opens VS Code → File menu → New File → types name |

---

## Project Structure

```
sai-amd/
├── server/
│   ├── main.py              # FastAPI + dual WebSocket gateway
│   ├── router.py            # 3-way task classifier (Qwen)
│   ├── executor.py          # SIMPLE track handler
│   ├── playwright_agent.py  # BROWSER track — Playwright loop
│   ├── vision_agent.py      # DESKTOP track — Qwen-VL vision loop
│   ├── annotator.py         # Screenshot annotation (rulers + crosshair)
│   ├── qwen_client.py       # Qwen API wrapper (vLLM/OpenAI-compat)
│   ├── models.py            # Shared Pydantic models
│   ├── requirements.txt
│   └── .env.example
├── client/
│   ├── client.py            # Screen capture + PyAutoGUI executor
│   ├── playwright_client.py # Playwright smoke test
│   ├── requirements.txt
│   └── .env.example
├── ui/
│   ├── index.html           # Status panel + text input
│   └── app.js               # WebSocket state machine
├── setup.sh
└── README.md
```

---

## AMD Stack

```
AMD Instinct MI300X (192GB HBM3)
  └── ROCm Platform
        └── vLLM (ROCm build)
              ├── Qwen2.5-72B-Instruct  — routing + simple execution + Playwright reasoning
              └── Qwen2-VL-72B-Instruct — vision agent loop (screenshot → action)
```

---

## What's Preserved from V1 (The Winning Parts)

| Innovation | Status |
|---|---|
| Plan → Act → Verify agent loop | Preserved |
| Cycle detection (1–6 action patterns) | Preserved |
| Verification gate (no done=true on action step) | Preserved |
| Sliding window history (system + last 3 pairs) | Preserved |
| Annotated vision pipeline (rulers + crosshair) | Preserved |
| Resolution-independent [0,1000]×[0,1000] coordinates | Preserved |
| Pydantic structured outputs with validation | Preserved |
| Coordinate guardrails (client + server side) | Preserved |

*Built on a proven foundation. Upgraded for AMD.*
