"""Lazy-loaded local faster-whisper speech-to-text engine."""
from __future__ import annotations
import logging
import threading
import numpy as np
from app.config import settings

logger = logging.getLogger(__name__)

class STTEngine:
    def __init__(self) -> None:
        self._model = None
        self._lock = threading.Lock()

    def _get_model(self):
        if self._model is None:
            with self._lock:
                if self._model is None:
                    from faster_whisper import WhisperModel
                    self._model = WhisperModel(settings.stt_model_size, device=settings.stt_device, compute_type=settings.stt_compute_type)
        return self._model

    def transcribe_pcm16(self, pcm16_bytes: bytes, sample_rate: int = 16000) -> str:
        if not pcm16_bytes:
            return ""
        audio = np.frombuffer(pcm16_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        segments, _info = self._get_model().transcribe(audio, language="en", vad_filter=False, beam_size=1, condition_on_previous_text=False)
        return " ".join(seg.text.strip() for seg in segments).strip()

stt_engine = STTEngine()
