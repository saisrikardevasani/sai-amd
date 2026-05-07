"""
Shared Pydantic models for Sai V2 AMD.
All LLM structured outputs and WebSocket message types live here.
"""
import typing
from pydantic import BaseModel, Field, model_validator


# ---------------------------------------------------------------------------
# LLM structured output models
# ---------------------------------------------------------------------------

class RoutingDecision(BaseModel):
    track: typing.Literal["SIMPLE", "BROWSER", "DESKTOP"]
    reasoning: str


class SimpleAction(BaseModel):
    command: typing.Literal["type_text", "open_url", "press_hotkey", "keyboard_type", "escalate"]
    text: typing.Optional[str] = None
    url: typing.Optional[str] = None
    keys: typing.Optional[list[str]] = None


class AgentAction(BaseModel):
    explanation: str
    command: typing.Literal[
        "click", "type_text", "keyboard_type", "open_url",
        "press_hotkey", "scroll", "wait",
    ]
    x: typing.Optional[int] = Field(default=None, ge=0, le=1000)
    y: typing.Optional[int] = Field(default=None, ge=0, le=1000)
    text: typing.Optional[str] = None
    url: typing.Optional[str] = None
    keys: typing.Optional[list[str]] = None
    amount: typing.Optional[int] = None
    done: bool = False

    @model_validator(mode="after")
    def click_requires_coords(self) -> "AgentAction":
        if self.command == "click" and (self.x is None or self.y is None):
            raise ValueError("click command requires both x and y in [0, 1000]")
        return self


class PlaywrightAction(BaseModel):
    tool: typing.Literal["navigate", "click", "type", "snapshot", "scroll", "done"]
    args: dict = Field(default_factory=dict)
    reasoning: str


class ConversationSummary(BaseModel):
    summary: str


# ---------------------------------------------------------------------------
# WebSocket message types — server → UI
# ---------------------------------------------------------------------------

class StatusEvent(BaseModel):
    type: typing.Literal["status"] = "status"
    message: str
    color: typing.Literal["yellow", "blue", "green", "red"] = "yellow"


class StepEvent(BaseModel):
    type: typing.Literal["step"] = "step"
    n: int
    message: str


class TrackEvent(BaseModel):
    type: typing.Literal["track"] = "track"
    track: typing.Literal["SIMPLE", "BROWSER", "DESKTOP"]


class DoneEvent(BaseModel):
    type: typing.Literal["done"] = "done"
    message: str = "Task complete"


class ErrorEvent(BaseModel):
    type: typing.Literal["error"] = "error"
    message: str


# ---------------------------------------------------------------------------
# WebSocket message types — UI → server
# ---------------------------------------------------------------------------

class CommandMessage(BaseModel):
    type: typing.Literal["command"] = "command"
    text: str


# ---------------------------------------------------------------------------
# WebSocket message types — client → server
# ---------------------------------------------------------------------------

class ScreenCapturedMessage(BaseModel):
    event: typing.Literal["screen_captured"] = "screen_captured"
    image_base64: str
    width: int
    height: int
    app_context: dict = Field(default_factory=dict)


class ClientReadyMessage(BaseModel):
    event: typing.Literal["ready"] = "ready"
    screen_width: int
    screen_height: int
