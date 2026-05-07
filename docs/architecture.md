# Sai — Text-Native Agentic Desktop Co-Pilot
### AMD Developer Hackathon Edition

> *"Navigate to Twitter privacy settings and turn off data sharing."*
> Sai reads your command, decides whether to use Playwright MCP (browser) or the Vision Agent (desktop), and executes autonomously — zero voice, zero setup friction.

---

## What Changed From V1 (Amazon Nova Hackathon)

| Component | Sai V1 (Won Amazon Nova) | Sai V2 (AMD Hackathon) |
|---|---|---|
| Input | Voice (Picovoice + ElevenLabs) | Text input via Web UI |
| Vision Model | Amazon Nova Pro | **Qwen-VL on AMD MI300X** |
| Routing Model | Amazon Nova Lite | **Qwen on AMD MI300X** |
| Browser Automation | PyAutoGUI + Screenshots | **Playwright MCP** (accessibility tree) |
| Desktop Automation | PyAutoGUI + Screenshots | PyAutoGUI + Qwen-VL Vision Loop |
| Status Feedback | NSPanel (macOS-only overlay) | **Live Web Status Panel** (cross-platform) |
| Platform | macOS only | Cross-platform |

**Core innovation is preserved:** Plan → Act → Verify vision agent loop, cycle detection, verification gate, sliding window history. Everything that won V1 stays. We swap the model stack and add a smarter routing layer.

---

## Architecture Overview

```mermaid
graph TB
    subgraph UI["Web UI (Browser)"]
        TI["Text Input Box"]
        SP["Live Status Panel<br/>WebSocket-driven"]
        SV["Session Viewer<br/>Step-by-step log"]
    end

    subgraph CLIENT["Local Client (Python)"]
        SC["Screen Capture<br/>+ App Context"]
        EX["PyAutoGUI Executor<br/>Click · Type · Scroll · Hotkey"]
        PM["Playwright MCP Client<br/>Browser Automation"]
    end

    subgraph SERVER["FastAPI Server (AMD Cloud)"]
        WS["WebSocket Gateway<br/>Bidirectional"]

        subgraph BRAIN["Multi-Model Brain — Qwen on AMD MI300X"]
            TR["Task Router<br/>Qwen — 3-way classify"]
            SE["Simple Executor<br/>Qwen — JSON command gen"]
            VL["Vision Agent Loop<br/>Qwen-VL Multimodal"]
            PA["Playwright Agent<br/>Qwen + MCP Tools"]
        end
    end

    subgraph AMD["AMD Developer Cloud"]
        GPU["AMD Instinct MI300X"]
        QW["Qwen (Text) — vLLM/ROCm"]
        QV["Qwen-VL (Vision) — vLLM/ROCm"]
    end

    TI -->|Command text| WS
    WS -->|Task| TR

    TR -->|SIMPLE| SE
    TR -->|BROWSER| PA
    TR -->|DESKTOP| VL

    SE -->|Single command| WS
    PA -->|Playwright MCP calls| PM
    VL -->|Step commands| WS
    VL -->|capture_screen| SC
    SC -->|Screenshot + App Context| VL

    WS -->|Commands| EX
    PM -->|Browser actions| EX

    WS -->|Status events| SP
    WS -->|Step log| SV

    BRAIN --> AMD

    style UI fill:#0f3460,stroke:#e94560,color:#eee
    style CLIENT fill:#1a1a2e,stroke:#e94560,color:#eee
    style SERVER fill:#16213e,stroke:#0ea5e9,color:#eee
    style BRAIN fill:#0d1117,stroke:#0ea5e9,color:#eee
    style AMD fill:#1a1a2e,stroke:#f59e0b,color:#eee
```

---

## Three-Way Task Routing

The biggest architectural upgrade over V1. Instead of SIMPLE/ADVANCED, Sai V2 classifies every command into three tracks:

```mermaid
flowchart TD
    INPUT([User Text Command]) --> ROUTER

    ROUTER{"Qwen Task Router<br/>~150ms"}

    ROUTER -->|SIMPLE| SIMPLE["Single fire-and-forget action<br/>Open app · Press hotkey · Open URL"]
    ROUTER -->|BROWSER| BROWSER["Web task in browser<br/>Navigate · Fill form · Scrape · Toggle settings"]
    ROUTER -->|DESKTOP| DESKTOP["Native app task<br/>Code editor · Desktop GUI · Non-browser UI"]

    SIMPLE --> SE["Qwen Simple Executor<br/>JSON command → PyAutoGUI"]
    BROWSER --> PA["Playwright MCP Agent<br/>Accessibility tree — no vision needed"]
    DESKTOP --> VL["Qwen-VL Vision Agent Loop<br/>Screenshot → Plan → Act → Verify"]

    SE --> DONE([Task Complete])
    PA --> DONE
    VL --> DONE

    style INPUT fill:#10b981,stroke:#059669,color:#fff
    style DONE fill:#10b981,stroke:#059669,color:#fff
    style BROWSER fill:#7c3aed,stroke:#6d28d9,color:#fff
    style DESKTOP fill:#0ea5e9,stroke:#0284c7,color:#fff
    style SIMPLE fill:#f59e0b,stroke:#d97706,color:#000
```

### Why Three Tracks?

| Track | Why | Speed |
|---|---|---|
| SIMPLE | No screen interaction needed at all | ~200ms |
| BROWSER | Playwright MCP uses accessibility tree — deterministic, no vision model cost | ~500ms–2s |
| DESKTOP | Vision model required — operates at pixel layer for any native app | ~2s/step |

**The BROWSER track is the key upgrade.** In V1, navigating Twitter privacy settings required 6–8 Nova Pro vision steps (~12–16 seconds). With Playwright MCP, the same task runs deterministically via accessibility tree in 1–2 seconds, zero vision model calls.

---

## Playwright MCP Agent — Browser Track Deep Dive

```mermaid
sequenceDiagram
    participant U as User
    participant W as Web UI
    participant S as FastAPI Server
    participant Q as Qwen (AMD)
    participant P as Playwright MCP
    participant B as Browser

    U->>W: "Turn off data sharing on Twitter"
    W->>S: WebSocket — task text
    S->>Q: Classify task
    Q->>S: BROWSER

    Note over S: Playwright Agent Loop

    loop Until complete
        S->>Q: Task + accessibility snapshot + history
        Q->>S: MCP tool call {navigate / click / type / extract}
        S->>P: Execute MCP tool
        P->>B: Playwright action
        B->>P: Result + new snapshot
        P->>S: Updated accessibility tree
        S->>W: Status event (step N complete)
    end

    S->>W: Task complete
    W->>U: Result displayed in status panel
```

**What Playwright MCP provides (free, MIT licensed):**
- `browser_navigate` — go to URL
- `browser_click` — click element by accessibility label
- `browser_type` — fill input fields
- `browser_snapshot` — get full accessibility tree as structured text
- `browser_take_screenshot` — visual capture when needed
- `browser_evaluate` — run JavaScript

No vision model needed for any of these. Qwen reads the accessibility tree as structured text and decides what to click next.

---

## Vision Agent Loop — Desktop Track (Preserved from V1)

For native desktop apps (code editors, Finder, settings panels outside browsers), the original Plan → Act → Verify loop runs with Qwen-VL replacing Nova Pro:

```mermaid
flowchart TD
    START([Desktop Task]) --> PLAN

    PLAN["Step 1: Analyze Screenshot<br/>Qwen-VL formulates numbered plan"]
    PLAN --> ACT

    ACT["Execute ONE Action<br/>click · type · scroll · hotkey"]
    ACT --> WAIT["Wait 2s for UI settle"]
    WAIT --> CAPTURE["Capture + Annotate Screenshot<br/>Edge rulers + last-click crosshair"]
    CAPTURE --> VERIFY

    VERIFY{"Did action succeed?<br/>Qwen-VL visual check"}
    VERIFY -->|"Complete"| DONE([Signal done=true])
    VERIFY -->|"More steps"| ACT
    VERIFY -->|"Failed"| RECOVER

    RECOVER["Adjust approach<br/>Different element or method"]
    RECOVER --> ACT

    subgraph GUARDRAILS["Safety Guardrails — Unchanged from V1"]
        G1["Cycle Detection — patterns of 1–6 actions"]
        G2["Stuck Recovery — force strategy change"]
        G3["Hard Bail — 3× cycle repetition"]
        G4["Verification Gate — no done=true on action step"]
        G5["Sliding Window — system prompt + last 3 exchanges"]
    end

    VERIFY -.-> GUARDRAILS

    style START fill:#0ea5e9,stroke:#0284c7,color:#fff
    style DONE fill:#10b981,stroke:#059669,color:#fff
    style GUARDRAILS fill:#7c3aed,stroke:#6d28d9,color:#fff
```

**Annotated Vision Pipeline (preserved from V1):**
1. Native screen capture → LANCZOS downsample to 1440×900
2. Red tick marks at `[200, 400, 600, 800, 1000]` on edges — spatial reference
3. Lime-green crosshair at last click — self-correction
4. Normalized `[0, 1000] × [0, 1000]` coordinate space — resolution independent

---

## End-to-End Request Flow

```mermaid
sequenceDiagram
    participant U as User
    participant W as Web UI
    participant S as FastAPI Server
    participant Q as Qwen on AMD
    participant QV as Qwen-VL on AMD
    participant P as Playwright MCP
    participant C as Local Client

    U->>W: Types command
    W->>S: WebSocket — {command: "..."}
    S->>W: Status — "Routing task..."

    S->>Q: Classify — SIMPLE / BROWSER / DESKTOP

    alt SIMPLE
        Q->>S: JSON command
        S->>C: Execute (PyAutoGUI)
        S->>W: Done
    else BROWSER
        Q->>S: BROWSER
        S->>W: Status — "Using Playwright..."
        loop Playwright Agent
            S->>Q: snapshot + task
            Q->>S: MCP tool call
            S->>P: Execute tool
            P->>S: New snapshot
            S->>W: Step update
        end
        S->>W: Done
    else DESKTOP
        Q->>S: DESKTOP
        S->>W: Status — "Vision agent active..."
        loop Vision Agent (up to 25 steps)
            S->>C: capture_screen
            C->>S: Annotated screenshot
            S->>QV: Screenshot + task + history
            QV->>S: {command, x, y} or {done: true}
            S->>C: Execute action
            S->>W: Step update
        end
        S->>W: Done
    end
```

---

## Live Web Status Panel (Replaces NSPanel)

Instead of macOS-only NSPanel overlay, Sai V2 runs a browser-based status panel over WebSocket:

```
┌─────────────────────────────────────────────────┐
│  Sai — AMD Edition                    ● ACTIVE  │
├─────────────────────────────────────────────────┤
│  Command: Turn off data sharing on Twitter      │
│  Track: BROWSER (Playwright MCP)                │
├─────────────────────────────────────────────────┤
│  ✓ Step 1 — Navigated to twitter.com/settings   │
│  ✓ Step 2 — Clicked "Privacy and Safety"        │
│  ⟳ Step 3 — Locating data sharing toggle...     │
├─────────────────────────────────────────────────┤
│  [  Enter a command...                      → ] │
└─────────────────────────────────────────────────┘
```

**Status colors:**
- 🟡 Yellow — routing / planning
- 🔵 Blue — executing step
- 🟢 Green — task complete
- 🔴 Red — cycle detected / recovering

---

## Tech Stack

| Layer | V1 Technology | V2 Technology | Reason |
|---|---|---|---|
| Input | Picovoice + ElevenLabs + PyAudio | **Web UI text box** | Cross-platform, removes 3 paid APIs |
| Vision Model | Amazon Nova Pro | **Qwen-VL (AMD MI300X / ROCm)** | AMD track, open source |
| Routing Model | Amazon Nova Lite | **Qwen (AMD MI300X / ROCm)** | AMD track, open source |
| Browser Automation | PyAutoGUI + screenshots | **Playwright MCP** | Deterministic, free, no vision cost |
| Desktop Automation | PyAutoGUI + screenshots | PyAutoGUI + Qwen-VL (preserved) | Still best approach for native apps |
| Status Feedback | NSPanel (macOS only) | **FastAPI WebSocket + React panel** | Cross-platform, better demo |
| Serving | — | **vLLM on ROCm** | AMD-native inference |
| Compute | AWS Bedrock | **AMD Developer Cloud (MI300X)** | Hackathon requirement |

---

## AMD Stack Detail

```
AMD Instinct MI300X
        │
   ROCm Platform
        │
   vLLM (ROCm build)
        │
   ┌────┴────┐
Qwen      Qwen-VL
(Text)    (Vision)
Router    Agent Loop
Executor
```

- **Qwen** — task routing + simple execution + Playwright agent reasoning
- **Qwen-VL** — vision agent loop for desktop tasks (screenshot → action)
- **vLLM on ROCm** — serves both models, batched inference
- **AMD MI300X** — 192GB HBM3 handles both models simultaneously

---

## What's Preserved from V1 (The Winning Parts)

| Innovation | Status |
|---|---|
| Plan → Act → Verify agent loop | ✅ Preserved |
| Cycle detection (1–6 action patterns) | ✅ Preserved |
| Verification gate (no done=true on action step) | ✅ Preserved |
| Sliding window history (system + last 3) | ✅ Preserved |
| Annotated vision pipeline (rulers + crosshair) | ✅ Preserved |
| Resolution-independent coordinate system | ✅ Preserved |
| Three-tier model routing | ✅ Upgraded (2-way → 3-way) |
| NSPanel overlay | ❌ Replaced with Web Status Panel |
| Voice pipeline | ❌ Removed |

---

## Project Structure

```
sai-amd/
├── server/
│   ├── main.py              # FastAPI + WebSocket gateway
│   ├── router.py            # 3-way task classifier (Qwen)
│   ├── playwright_agent.py  # Playwright MCP agent loop
│   ├── vision_agent.py      # Qwen-VL vision loop (from V1)
│   ├── executor.py          # Simple command executor
│   ├── annotator.py         # Screenshot annotation pipeline
│   └── requirements.txt
├── client/
│   ├── client.py            # Screen capture + PyAutoGUI executor
│   └── requirements.txt
├── ui/
│   ├── index.html           # Text input + live status panel
│   └── status.js            # WebSocket status updates
└── README.md
```

---

**Built on a proven foundation. Upgraded for AMD.**
*Sai V1 won the Amazon Nova AI Hackathon. V2 brings the same agentic core to open-source models on AMD MI300X.*
