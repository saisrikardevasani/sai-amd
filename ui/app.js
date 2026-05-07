/**
 * Sai V2 AMD — Web UI WebSocket client
 * State machine: IDLE → ROUTING → EXECUTING → DONE/ERROR → IDLE
 * Vanilla JS, zero dependencies.
 */

// Derive server URL from current page host so the UI works on any deployment.
// Token is read from the <meta name="sai-token"> tag injected by the server,
// falling back to the SAI_TOKEN query param for local file:// usage.
const _host   = window.location.hostname || "localhost";
const _port   = window.location.port || "8080";
const _token  = document.querySelector('meta[name="sai-token"]')?.content
             || new URLSearchParams(window.location.search).get("token")
             || "";
const WS_URL  = `ws://${_host}:${_port}/ws/ui?token=${encodeURIComponent(_token)}`;
const RECONNECT_BASE = 1000;
const RECONNECT_MAX  = 15000;

// ---------------------------------------------------------------------------
// DOM refs
// ---------------------------------------------------------------------------

const $dot        = document.getElementById("status-dot");
const $cmdText    = document.getElementById("command-text");
const $trackBadge = document.getElementById("track-badge");
const $stepLog    = document.getElementById("step-log");
const $statusBar  = document.getElementById("status-bar");
const $input      = document.getElementById("cmd-input");
const $sendBtn    = document.getElementById("send-btn");
const $wsDot      = document.getElementById("ws-dot");
const $wsLabel    = document.getElementById("ws-label");

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------

let ws = null;
let reconnectDelay = RECONNECT_BASE;
let reconnectTimer = null;
let busy = false;
let stepCount = 0;
let lastPendingEntry = null;

// ---------------------------------------------------------------------------
// WebSocket management
// ---------------------------------------------------------------------------

function connect() {
  setWsState("connecting");
  ws = new WebSocket(WS_URL);

  ws.onopen = () => {
    setWsState("connected");
    reconnectDelay = RECONNECT_BASE;
    setInput(true);
    setStatus("Connected — ready", "green");
    setDot("green");
  };

  ws.onmessage = (e) => {
    let msg;
    try { msg = JSON.parse(e.data); }
    catch { return; }
    handleMessage(msg);
  };

  ws.onclose = () => {
    setWsState("disconnected");
    setInput(false);
    setStatus("Disconnected — reconnecting...", "red");
    setDot("");
    scheduleReconnect();
  };

  ws.onerror = () => {
    ws.close();
  };
}

function scheduleReconnect() {
  if (reconnectTimer) clearTimeout(reconnectTimer);
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    connect();
  }, reconnectDelay);
  reconnectDelay = Math.min(reconnectDelay * 2, RECONNECT_MAX);
}

// ---------------------------------------------------------------------------
// Message handler
// ---------------------------------------------------------------------------

function handleMessage(msg) {
  switch (msg.type) {
    case "status":
      setStatus(msg.message, msg.color || "yellow");
      setDot(msg.color || "yellow");
      break;

    case "track":
      showTrack(msg.track);
      break;

    case "step":
      if (lastPendingEntry) {
        lastPendingEntry.classList.remove("pending");
        lastPendingEntry.classList.add("done");
        const icon = lastPendingEntry.querySelector(".step-icon");
        if (icon) icon.innerHTML = "✓";
      }
      lastPendingEntry = addStep(msg.n, msg.message, "pending");
      break;

    case "done":
      if (lastPendingEntry) {
        lastPendingEntry.classList.remove("pending");
        lastPendingEntry.classList.add("done");
        const icon = lastPendingEntry.querySelector(".step-icon");
        if (icon) icon.innerHTML = "✓";
        lastPendingEntry = null;
      }
      addStep(null, msg.message || "Task complete", "done", "✓");
      setStatus("Task complete", "green");
      setDot("green");
      setBusy(false);
      break;

    case "error":
      if (lastPendingEntry) {
        lastPendingEntry.classList.remove("pending");
        lastPendingEntry.classList.add("error");
        const icon = lastPendingEntry.querySelector(".step-icon");
        if (icon) icon.innerHTML = "✗";
        lastPendingEntry = null;
      }
      addStep(null, msg.message, "error", "✗");
      setStatus(msg.message, "red");
      setDot("red");
      setBusy(false);
      break;
  }
}

// ---------------------------------------------------------------------------
// Send command
// ---------------------------------------------------------------------------

function sendCommand() {
  const text = $input.value.trim();
  if (!text || busy || !ws || ws.readyState !== WebSocket.OPEN) return;

  setBusy(true);
  clearStepLog();
  showTrack(null);
  setCurrentCommand(text);
  setStatus("Routing task...", "yellow");
  setDot("yellow");

  $input.value = "";

  ws.send(JSON.stringify({ type: "command", text }));
}

// ---------------------------------------------------------------------------
// UI helpers
// ---------------------------------------------------------------------------

function addStep(n, text, stateClass = "", icon = null) {
  stepCount++;
  const entry = document.createElement("div");
  entry.className = `step-entry ${stateClass}`;

  const iconEl = document.createElement("div");
  iconEl.className = "step-icon";

  if (stateClass === "pending" && !icon) {
    const spinner = document.createElement("div");
    spinner.className = "spinner";
    iconEl.appendChild(spinner);
  } else {
    iconEl.innerHTML = icon || "·";
  }

  const textEl = document.createElement("div");
  textEl.className = "step-text";
  if (n !== null) {
    const numSpan = document.createElement("span");
    numSpan.className = "step-num";
    numSpan.textContent = `${n}.`;
    textEl.appendChild(numSpan);
  }
  textEl.appendChild(document.createTextNode(text));

  entry.appendChild(iconEl);
  entry.appendChild(textEl);
  $stepLog.appendChild(entry);
  $stepLog.scrollTop = $stepLog.scrollHeight;
  return entry;
}

function clearStepLog() {
  $stepLog.innerHTML = "";
  stepCount = 0;
  lastPendingEntry = null;
}

function setStatus(message, color = "") {
  $statusBar.textContent = message;
  $statusBar.className = `status-bar ${color}`;
}

function setDot(color) {
  $dot.className = `status-dot ${color}`;
}

function showTrack(track) {
  if (!track) {
    $trackBadge.className = "track-badge";
    $trackBadge.textContent = "";
    return;
  }
  $trackBadge.className = `track-badge ${track}`;
  $trackBadge.textContent = track;
}

function setCurrentCommand(text) {
  $cmdText.textContent = text;
  $cmdText.className = "command-text active";
}

function setBusy(state) {
  busy = state;
  setInput(!state);
}

function setInput(enabled) {
  $input.disabled = !enabled;
  $sendBtn.disabled = !enabled;
  if (enabled) $input.focus();
}

function setWsState(state) {
  $wsDot.className = `ws-dot ${state}`;
  const labels = { connected: "Connected", connecting: "Connecting...", disconnected: "Disconnected" };
  $wsLabel.textContent = labels[state] || state;
}

// ---------------------------------------------------------------------------
// Event listeners
// ---------------------------------------------------------------------------

$sendBtn.addEventListener("click", sendCommand);

$input.addEventListener("keydown", (e) => {
  if (e.key === "Enter") sendCommand();
});

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------

connect();
