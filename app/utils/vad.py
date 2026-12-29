"""
Voice Activity Detection using Silero-VAD (free, Apache-2.0, ONNX/torch,
runs comfortably on CPU with <1ms per 30ms audio frame). Used to detect
end-of-utterance so we know when to stop buffering mic audio and send it
to STT, for end-of-utterance detection in the local microphone pipeline.
"""
from __future__ import annotations

import numpy as np
import torch

SAMPLE_RATE = 16000
FRAME_MS = 32
FRAME_SIZE = 512


class SileroVAD:
    def __init__(self, threshold: float = 0.5, silence_ms: int = 600) -> None:
        self.model, _ = torch.hub.load(
            repo_or_dir="snakers4/silero-vad", model="silero_vad", trust_repo=True
        )
        self.threshold = threshold
        self.silence_frames_needed = silence_ms // FRAME_MS
        self._silence_run = 0
        self._speech_started = False

    def reset(self) -> None:
        self._silence_run = 0
        self._speech_started = False

    def process_frame(self, pcm16_frame: bytes) -> dict:

        audio_np = np.frombuffer(pcm16_frame, dtype=np.int16).astype(np.float32) / 32768.0
        if audio_np.size != FRAME_SIZE:
            raise ValueError(f"Silero VAD expects {FRAME_SIZE} samples ({FRAME_SIZE * 2} bytes) per frame; received {audio_np.size} samples")
        tensor = torch.from_numpy(audio_np)
        speech_prob = self.model(tensor, SAMPLE_RATE).item()

        is_speech = speech_prob >= self.threshold
        utterance_ended = False

        if is_speech:
            self._speech_started = True
            self._silence_run = 0
        elif self._speech_started:
            self._silence_run += 1
            if self._silence_run >= self.silence_frames_needed:
                utterance_ended = True
                self._speech_started = False
                self._silence_run = 0

        return {
            "is_speech": is_speech,
            "utterance_ended": utterance_ended,
            "prob": speech_prob,
        }
