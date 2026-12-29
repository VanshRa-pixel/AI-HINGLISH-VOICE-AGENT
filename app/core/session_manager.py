"""
CallSession orchestrates one local voice session end-to-end:
  mic audio -> VAD -> STT -> LLM (+ tools) -> TTS -> speaker audio

It owns the conversation transcript, the coarse state machine, and all
Supabase logging (voice sessions, chat history, simulated calendar bookings).

This lower-level session manager is retained for modular audio integrations. The active terminal runner uses WebChatSession so deterministic customer intake is shared with the browser interface.
"""
from __future__ import annotations

import datetime as dt
import asyncio
from zoneinfo import ZoneInfo
import logging
import re
from typing import AsyncGenerator

from app.core.state_machine import CallState, StateMachine
from app.config import settings
from app.db.supabase_client import repo
from app.llm.llm_engine import llm_engine, new_conversation
from app.stt.stt_engine import stt_engine
from app.tts.tts_engine import tts_engine
from app.utils.vad import SileroVAD

logger = logging.getLogger("session_manager")

INITIAL_GREETING = "Hello, I'm Riley, your AI assistant. How can I help you today?"


class CallSession:
    def __init__(self, call_sid: str, phone_number: str) -> None:
        self.call_sid = call_sid
        self.phone_number = phone_number
        self.state_machine = StateMachine()
        self.vad = SileroVAD()
        self._audio_buffer = bytearray()

        customer = repo.get_or_create_customer(phone_number)
        self.customer_id = customer["id"]
        self.customer_name = customer.get("full_name")

        call_row = repo.start_call(self.customer_id, call_sid)
        self.call_id = call_row["id"]

        try:
            clinic_tz = ZoneInfo(settings.default_timezone)
        except Exception:
            clinic_tz = ZoneInfo("Asia/Kolkata")
        today_str = dt.datetime.now(clinic_tz).strftime("%Y-%m-%d (%A)")
        self.today_str = today_str
        self.conversation = new_conversation(self.customer_name, today_str)

    # ---------------- Lifecycle ----------------
    async def greet(self) -> AsyncGenerator[bytes, None]:
        self.state_machine.transition(CallState.GREETING)
        self._log_turn("assistant", INITIAL_GREETING)
        self.conversation.append({"role": "assistant", "content": INITIAL_GREETING})
        async for audio_chunk in tts_engine.synthesize_stream(INITIAL_GREETING):
            yield audio_chunk
        self.state_machine.transition(CallState.LISTENING)

    def end_call(self, reason: str = "normal_hangup", summary: str | None = None) -> None:
        if self.state_machine.is_terminal():
            return
        self.state_machine.transition(CallState.ENDED)
        llm_engine.clear_pending_action(self.call_id)
        repo.end_call(self.call_id, status="completed", end_reason=reason, summary=summary)

    # ---------------- Audio ingestion ----------------
    async def handle_audio_frame(self, pcm16_frame: bytes) -> AsyncGenerator[bytes, None]:
        """Feed one VAD-frame-sized chunk of mic audio. If the frame completes
        an utterance, this drives STT -> LLM -> TTS and yields response audio
        chunks. Otherwise yields nothing (still buffering)."""
        vad_result = self.vad.process_frame(pcm16_frame)
        self._audio_buffer.extend(pcm16_frame)

        if not vad_result["utterance_ended"]:
            return

        utterance_audio = bytes(self._audio_buffer)
        self._audio_buffer.clear()
        self.vad.reset()

        if len(utterance_audio) < 3200:  # <~100ms of audio, ignore noise blips
            return

        async for chunk in self._process_utterance(utterance_audio):
            yield chunk

    async def _process_utterance(self, pcm16_audio: bytes) -> AsyncGenerator[bytes, None]:
        self.state_machine.transition(CallState.THINKING)

        user_text = await asyncio.to_thread(stt_engine.transcribe_pcm16, pcm16_audio)
        if not user_text.strip():
            self.state_machine.transition(CallState.LISTENING)
            return

        self._log_turn("user", user_text)
        self.conversation.append({"role": "user", "content": user_text})

        # End only on a clear standalone goodbye intent; incidental words such as
        # "bye" inside another sentence must not terminate the session.
        farewell = re.sub(r"[^a-z ]", "", user_text.lower()).strip()
        if farewell in {"goodbye", "bye", "end the call", "thats all", "that is all", "im done", "i am done", "done for now", "thanks", "thank you", "thank you very much"}:
            closing = "Thank you for choosing Riley. Have a great day. Goodbye."
            self.state_machine.transition(CallState.ENDING)
            self.conversation.append({"role": "assistant", "content": closing})
            self._log_turn("assistant", closing)
            async for audio_chunk in tts_engine.synthesize_stream(closing):
                yield audio_chunk
            self.end_call(reason="user_goodbye", summary="User ended the local voice session.")
            return

        def on_tool_call(name: str, args: dict, result: dict) -> None:
            self._log_turn("tool", f"{name}({args})", tool_name=name, tool_args=args, tool_result=result)

        self.state_machine.transition(CallState.SPEAKING)
        full_reply = ""
        sentence_buffer = ""

        async for token in llm_engine.generate_reply(
            self.conversation, self.customer_id, self.call_id, on_tool_call=on_tool_call
        ):
            full_reply += token
            sentence_buffer += token
            # Flush to TTS at sentence boundaries for low-latency streaming
            if any(sentence_buffer.rstrip().endswith(p) for p in (".", "!", "?", ":")):
                async for audio_chunk in tts_engine.synthesize_stream(sentence_buffer):
                    yield audio_chunk
                sentence_buffer = ""

        if sentence_buffer.strip():
            async for audio_chunk in tts_engine.synthesize_stream(sentence_buffer):
                yield audio_chunk

        self.conversation.append({"role": "assistant", "content": full_reply})
        self._log_turn("assistant", full_reply)
        self.state_machine.transition(CallState.LISTENING)

    # ---------------- Logging ----------------
    def _log_turn(self, role: str, content: str, **kwargs) -> None:
        repo.log_chat_turn(self.call_id, self.customer_id, role, content, **kwargs)
