"""Speech-to-text adapter architecture with local faster-whisper default."""

from __future__ import annotations

import abc
import time
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from config_loader import write_json_atomic


def load_pcm16_wav_as_float32(audio_wav: Path) -> tuple[np.ndarray, int]:
    """Load PCM 16-bit WAV directly with stdlib wave + numpy (bypasses PyAV version bugs)."""
    with wave.open(str(audio_wav), "rb") as wf:
        channels = wf.getnchannels()
        sample_rate = wf.getframerate()
        sampwidth = wf.getsampwidth()
        frames = wf.getnframes()
        raw = wf.readframes(frames)

    if sampwidth != 2:
        raise ValueError(f"Expected 16-bit PCM WAV, got sampwidth={sampwidth}")
    if frames == 0 or not raw:
        raise RuntimeError(f"Audio file contains 0 samples: {audio_wav}")

    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        arr = arr.reshape(-1, channels).mean(axis=1)
    return arr, sample_rate


def format_timestamp(seconds: float) -> str:
    """Format seconds as MM:SS (or HH:MM:SS when >= 1 hour)."""
    sec = max(0, int(round(seconds)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def build_initial_prompt(
    title: str = "",
    speaker: str = "",
    domain_glossary: Optional[List[str]] = None,
) -> str:
    """Construct concise Korean domain prompt to improve proper-noun recognition."""
    parts: List[str] = []
    if title:
        parts.append(f"강의 제목: {title}.")
    if speaker:
        parts.append(f"강사: {speaker}.")
    if domain_glossary:
        terms = ", ".join(t.strip() for t in domain_glossary if t and t.strip())
        if terms:
            parts.append(f"주요 용어: {terms}.")
    return " ".join(parts).strip()


class BaseTranscriber(abc.ABC):
    """Abstract STT backend so local Whisper or future cloud APIs can swap cleanly."""

    @abc.abstractmethod
    def transcribe(
        self,
        audio_wav: Path,
        language: str = "ko",
        initial_prompt: str = "",
        offset_sec: float = 0.0,
    ) -> Dict[str, Any]:
        """Return transcript dictionary with segments, stats, and metadata."""


def detect_compute_device(requested_device: str = "auto", requested_compute: str = "int8") -> tuple[str, str]:
    """Detect CUDA support via ctranslate2, falling back cleanly to CPU int8."""
    if requested_device and requested_device != "auto":
        return requested_device, requested_compute
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda", "float16"
    except Exception:
        pass
    return "cpu", requested_compute or "int8"


class FasterWhisperTranscriber(BaseTranscriber):
    """Local faster-whisper transcription engine (CUDA float16 or CPU int8)."""

    def __init__(
        self,
        model_name: str = "large-v3-turbo",
        device: str = "auto",
        compute_type: str = "int8",
        cpu_threads: int = 6,
        beam_size: int = 5,
        vad_filter: bool = True,
    ) -> None:
        self.model_name = model_name
        self.device, self.compute_type = detect_compute_device(device, compute_type)
        self.cpu_threads = int(cpu_threads)
        self.beam_size = int(beam_size)
        self.vad_filter = bool(vad_filter)
        self._model = None

    def _load_model(self):
        if self._model is None:
            from faster_whisper import WhisperModel

            kwargs: Dict[str, Any] = {
                "device": self.device,
                "compute_type": self.compute_type,
            }
            if self.device == "cpu" and self.cpu_threads > 0:
                kwargs["cpu_threads"] = self.cpu_threads
            self._model = WhisperModel(self.model_name, **kwargs)
        return self._model

    def transcribe(
        self,
        audio_wav: Path,
        language: str = "ko",
        initial_prompt: str = "",
        offset_sec: float = 0.0,
    ) -> Dict[str, Any]:
        audio_wav = Path(audio_wav)
        if not audio_wav.exists():
            raise FileNotFoundError(f"Normalized audio file not found: {audio_wav}")

        audio_np, sample_rate = load_pcm16_wav_as_float32(audio_wav)
        if sample_rate != 16000:
            raise ValueError(f"Expected 16kHz normalized WAV for faster-whisper, got {sample_rate}Hz")

        t_load_start = time.monotonic()
        model = self._load_model()
        load_sec = time.monotonic() - t_load_start

        t0 = time.monotonic()
        segments_iter, info = model.transcribe(
            audio_np,
            language=language,
            beam_size=self.beam_size,
            vad_filter=self.vad_filter,
            condition_on_previous_text=False,
            initial_prompt=initial_prompt or None,
        )

        segments: List[Dict[str, Any]] = []
        for seg in segments_iter:
            text = (seg.text or "").strip()
            if not text:
                continue
            segments.append(
                {
                    "start": round(float(seg.start) + float(offset_sec), 2),
                    "end": round(float(seg.end) + float(offset_sec), 2),
                    "text": text,
                }
            )
        elapsed = time.monotonic() - t0
        audio_dur = float(getattr(info, "duration", 0.0) or 0.0)
        rtf = (elapsed / audio_dur) if audio_dur > 0 else 0.0

        return {
            "backend": "faster_whisper",
            "model": self.model_name,
            "device": self.device,
            "compute_type": self.compute_type,
            "language": getattr(info, "language", language),
            "language_probability": round(float(getattr(info, "language_probability", 0.0) or 0.0), 4),
            "initial_prompt": initial_prompt,
            "offset_sec": round(float(offset_sec), 2),
            "audio_duration_sec": round(audio_dur, 2),
            "load_sec": round(load_sec, 2),
            "elapsed_sec": round(elapsed, 2),
            "rtf": round(rtf, 3),
            "segment_count": len(segments),
            "char_count": sum(len(s["text"]) for s in segments),
            "segments": segments,
        }


def save_transcript_outputs(transcript: Dict[str, Any], out_json: Path, out_txt: Path) -> None:
    """Persist transcript JSON and timestamp-prefixed plain text."""
    write_json_atomic(out_json, transcript)
    out_txt.parent.mkdir(parents=True, exist_ok=True)
    lines: List[str] = []
    for seg in transcript.get("segments", []):
        ts = format_timestamp(seg["start"])
        lines.append(f"[{ts}] {seg['text']}")
    out_txt.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def create_transcriber(stt_cfg: Dict[str, Any], model_override: Optional[str] = None) -> BaseTranscriber:
    """Factory returning configured STT backend."""
    backend = (stt_cfg.get("backend") or "faster_whisper").lower()
    if backend == "faster_whisper":
        return FasterWhisperTranscriber(
            model_name=model_override or stt_cfg.get("model", "large-v3-turbo"),
            device=stt_cfg.get("device", "auto"),
            compute_type=stt_cfg.get("compute_type", "int8"),
            cpu_threads=int(stt_cfg.get("cpu_threads", 6)),
            beam_size=int(stt_cfg.get("beam_size", 5)),
            vad_filter=bool(stt_cfg.get("vad_filter", True)),
        )
    raise ValueError(f"Unsupported STT backend: {backend}")
