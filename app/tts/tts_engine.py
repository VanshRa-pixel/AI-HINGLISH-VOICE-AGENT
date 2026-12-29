"""Lazy-loaded local Piper or Kokoro text-to-speech engine."""
from __future__ import annotations
import threading
from typing import AsyncGenerator
import numpy as np
from app.config import settings

class TTSEngine:
    def __init__(self) -> None:
        self.engine_name = settings.tts_engine.strip().lower()
        if self.engine_name not in {"piper", "kokoro"}:
            raise ValueError(f"Unknown TTS engine: {self.engine_name}. Use 'piper' or 'kokoro'.")
        self.output_sample_rate = 24000 if self.engine_name == "kokoro" else 22050
        self._lock = threading.Lock()
        self._piper_voice = None
        self._kokoro = None

    def _ensure_loaded(self) -> None:
        if self.engine_name == "piper" and self._piper_voice is None:
            with self._lock:
                if self._piper_voice is None:
                    from piper import PiperVoice
                    self._piper_voice = PiperVoice.load(settings.piper_model_path, config_path=settings.piper_config_path)
        elif self.engine_name == "kokoro" and self._kokoro is None:
            with self._lock:
                if self._kokoro is None:
                    from kokoro import KPipeline
                    self._kokoro = KPipeline(lang_code="a")

    async def synthesize_stream(self, text: str) -> AsyncGenerator[bytes, None]:
        if not text or not text.strip():
            return
        self._ensure_loaded()
        if self.engine_name == "piper":
            async for chunk in self._synthesize_piper(text):
                yield chunk
        else:
            async for chunk in self._synthesize_kokoro(text):
                yield chunk

    async def _synthesize_piper(self, text: str) -> AsyncGenerator[bytes, None]:
        """Support the current Piper AudioChunk API and the older synthesize_raw API."""
        voice = self._piper_voice
        if hasattr(voice, "synthesize"):
            for chunk in voice.synthesize(text):
                pcm = getattr(chunk, "audio_int16_bytes", None)
                if pcm:
                    yield pcm
                elif hasattr(chunk, "audio_float_array"):
                    audio = np.asarray(chunk.audio_float_array, dtype=np.float32)
                    yield (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()
        elif hasattr(voice, "synthesize_raw"):
            for chunk in voice.synthesize_raw(text):
                if isinstance(chunk, bytes):
                    yield chunk
                elif hasattr(chunk, "audio_int16_bytes"):
                    yield chunk.audio_int16_bytes
        else:
            raise RuntimeError("Installed Piper version has no supported synthesis API")

    async def _synthesize_kokoro(self, text: str) -> AsyncGenerator[bytes, None]:
        generator = self._kokoro(text, voice=settings.kokoro_voice)
        for _gs, _ps, audio in generator:
            if hasattr(audio, "detach"):
                audio = audio.detach().cpu().numpy()
            audio = np.asarray(audio, dtype=np.float32)
            yield (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16).tobytes()

tts_engine = TTSEngine()
