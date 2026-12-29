"""
Lightweight conversation state machine. The LLM handles the actual
natural-language reasoning and intent detection via tool calling, but we
track a coarse state per call for logging, analytics, timeouts, and to
drive things like "confirm before hanging up" behavior.

States:
  IDLE            -> session created, before greeting
  GREETING        -> playing the exact initial greeting
  LISTENING       -> waiting for / processing user speech
  THINKING        -> LLM generating a response (may involve tool calls)
  PROCESSING      -> handling a validated user turn
  SPEAKING        -> TTS playback in progress
  CONFIRMING      -> agent asked a yes/no confirmation, awaiting reply
  ENDING          -> wrap-up message playing, call about to close
  ENDED           -> call finished
"""
from __future__ import annotations

import enum


class CallState(str, enum.Enum):
    IDLE = "idle"
    GREETING = "greeting"
    LISTENING = "listening"
    THINKING = "thinking"
    PROCESSING = "processing"
    SPEAKING = "speaking"
    CONFIRMING = "confirming"
    ENDING = "ending"
    ENDED = "ended"


class StateMachine:
    def __init__(self, initial_state: CallState = CallState.GREETING) -> None:
        self.state = initial_state
        self._history: list[CallState] = [self.state]

    def transition(self, new_state: CallState) -> None:
        self.state = new_state
        self._history.append(new_state)

    @property
    def history(self) -> list[CallState]:
        return list(self._history)

    def is_terminal(self) -> bool:
        return self.state == CallState.ENDED
