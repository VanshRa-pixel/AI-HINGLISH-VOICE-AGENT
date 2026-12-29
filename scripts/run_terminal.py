"""Run Riley through the Mac's local microphone and speakers (no telephony)."""
from __future__ import annotations

import argparse
import asyncio
import logging
import queue
import sys
import uuid
import threading

import numpy as np
import sounddevice as sd

sys.path.insert(0, ".")

from api.web import WebChatSession
from app.stt.stt_engine import stt_engine
from app.tts.tts_engine import tts_engine
from app.utils.vad import FRAME_SIZE, SileroVAD

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("riley_terminal")

MIC_SAMPLE_RATE = 16000
MIN_UTTERANCE_BYTES = 3200


class TerminalVoiceAgent:
    """Local full-duplex-ish voice loop with VAD-triggered playback interruption.

    The mic callback continues capturing while TTS is playing. If VAD detects
    user speech, current playback is stopped immediately and that utterance is
    retained for STT. Acoustic echo behaviour depends on the Mac microphone and
    speaker setup; the browser voice UI may provide better echo cancellation.
    """

    def __init__(self) -> None:
        local_key = f"terminal-session-{uuid.uuid4()}"
        self.session = WebChatSession(local_key)
        self.vad = SileroVAD(threshold=0.55)
        self.mic_queue: queue.Queue[bytes] = queue.Queue(maxsize=300)
        self.audio_buffer = bytearray()
        self.stop_requested = False
        self.interrupted = False
        self._playback_samples = np.empty(0, dtype=np.int16)
        self._playback_position = 0
        self._playback_done = threading.Event()

    def _mic_callback(self, indata, frames, time_info, status) -> None:
        if status:
            logger.warning("Microphone status: %s", status)
        try:
            self.mic_queue.put_nowait(bytes(indata))
        except queue.Full:
            # Drop the oldest queued frame rather than blocking PortAudio.
            try:
                self.mic_queue.get_nowait()
                self.mic_queue.put_nowait(bytes(indata))
            except queue.Empty:
                pass

    def _next_frame(self, timeout: float = 0.03) -> bytes | None:
        try:
            return self.mic_queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def _output_callback(self, outdata, frames, time_info, status) -> None:
        if status:
            logger.debug("Speaker output status: %s", status)
        outdata.fill(0)
        start = self._playback_position
        end = min(start + frames, len(self._playback_samples))
        count = max(0, end - start)
        if count:
            outdata[:count, 0] = self._playback_samples[start:end]
            self._playback_position = end
        if self._playback_position >= len(self._playback_samples):
            self._playback_done.set()

    async def _speak(self, text: str) -> bool:
        """Play local TTS; return True if user speech interrupted playback."""
        if not text.strip():
            return False
        audio = bytearray()
        async for chunk in tts_engine.synthesize_stream(text):
            audio.extend(chunk)
        if not audio:
            logger.warning("TTS returned no audio")
            return False

        self._playback_samples = np.frombuffer(bytes(audio), dtype=np.int16)
        self._playback_position = 0
        self._playback_done.clear()
        self.interrupted = False
        with sd.OutputStream(
            samplerate=tts_engine.output_sample_rate,
            channels=1,
            dtype="int16",
            callback=self._output_callback,
        ) as output:
            try:
                while not self._playback_done.is_set():
                    frame = self._next_frame(timeout=0.025)
                    if frame is None:
                        await asyncio.sleep(0.005)
                        continue
                    vad_result = self.vad.process_frame(frame)
                    if vad_result["is_speech"] or self.vad._speech_started or vad_result["utterance_ended"]:
                        self.audio_buffer.extend(frame)
                    if vad_result["is_speech"]:
                        # Abort only the output stream; keep microphone capture alive.
                        output.abort()
                        self.interrupted = True
                        logger.info("TTS interrupted by user speech")
                        break
                    await asyncio.sleep(0)
            finally:
                if self.interrupted:
                    try:
                        output.abort()
                    except Exception:
                        pass
        return self.interrupted

    async def _handle_completed_utterance(self) -> None:
        audio = bytes(self.audio_buffer)
        self.audio_buffer.clear()
        self.vad.reset()
        if len(audio) < MIN_UTTERANCE_BYTES:
            return

        transcript = await asyncio.to_thread(stt_engine.transcribe_pcm16, audio)
        if not transcript.strip():
            reply = "Sorry, I didn't catch that. Could you please repeat?"
        else:
            logger.info("User speech transcribed (%d characters)", len(transcript))
            reply = await self.session.send(transcript)

        await self._speak(reply)
        if self.session.ended:
            self.stop_requested = True

    async def run(self) -> None:
        print("\nRiley local voice session started. Speak after the greeting. Press Ctrl+C to exit.\n")
        with sd.InputStream(
            samplerate=MIC_SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=FRAME_SIZE,
            callback=self._mic_callback,
        ):
            try:
                await self._speak(self.session.greeting)
                while not self.stop_requested:
                    frame = self._next_frame(timeout=0.1)
                    if frame is None:
                        await asyncio.sleep(0)
                        continue
                    vad_result = self.vad.process_frame(frame)
                    if vad_result["is_speech"] or self.vad._speech_started or vad_result["utterance_ended"]:
                        self.audio_buffer.extend(frame)
                    if vad_result["utterance_ended"]:
                        await self._handle_completed_utterance()
            except KeyboardInterrupt:
                logger.info("Local voice session interrupted by user")
            finally:
                if not self.session.ended:
                    try:
                        self.session.repo.end_call(
                            self.session.call_id,
                            status="completed",
                            end_reason="local_terminal_exit",
                            summary="Local microphone session ended by the user.",
                        )
                    except Exception:
                        logger.exception("Could not persist local session termination")
                print("\nRiley local voice session ended.\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Riley using your Mac microphone and speakers")
    parser.parse_args()
    asyncio.run(TerminalVoiceAgent().run())


if __name__ == "__main__":
    main()
