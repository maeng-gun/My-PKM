"""WASAPI Process Loopback audio capture and FFmpeg normalization."""

from __future__ import annotations

import json
import math
import queue
import shutil
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import psutil

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CS_PATH = SCRIPT_DIR / "native" / "ProcessLoopbackRecorder.cs"
CSC_CANDIDATES = [
    Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
    Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"),
]


def find_csc_compiler() -> Path:
    """Locate built-in .NET Framework C# compiler."""
    for cand in CSC_CANDIDATES:
        if cand.exists():
            return cand
    found = shutil.which("csc")
    if found:
        return Path(found)
    raise FileNotFoundError("csc.exe not found on Windows system.")


def ensure_process_loopback_binary(
    bin_dir: Path,
    cs_path: Optional[Path] = None,
    force_rebuild: bool = False,
) -> Path:
    """Compile ProcessLoopbackRecorder.cs automatically if missing or outdated."""
    src = Path(cs_path) if cs_path else DEFAULT_CS_PATH
    if not src.exists():
        raise FileNotFoundError(f"C# source not found: {src}")

    bin_dir = Path(bin_dir)
    bin_dir.mkdir(parents=True, exist_ok=True)
    exe_path = bin_dir / "ProcessLoopbackRecorder.exe"

    needs_build = force_rebuild or not exe_path.exists()
    if not needs_build and src.stat().st_mtime > exe_path.stat().st_mtime:
        needs_build = True

    if needs_build:
        csc = find_csc_compiler()
        cmd = [
            str(csc),
            "/nologo",
            "/unsafe",
            "/platform:x64",
            "/optimize+",
            f"/out:{exe_path}",
            str(src),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res.returncode != 0 or not exe_path.exists():
            raise RuntimeError(
                f"Failed to compile ProcessLoopbackRecorder.cs (rc={res.returncode}):\n"
                f"STDOUT: {res.stdout}\nSTDERR: {res.stderr}"
            )
    return exe_path


def find_ego_root_pid(process_name: str = "ego") -> Optional[int]:
    """Find the top-level browser process PID for ego.exe."""
    target = process_name.lower()
    if not target.endswith(".exe"):
        target_exe = target + ".exe"
    else:
        target_exe = target

    procs: Dict[int, psutil.Process] = {}
    for p in psutil.process_iter(["pid", "ppid", "name", "create_time"]):
        try:
            name = (p.info.get("name") or "").lower()
            if name == target_exe or name == target:
                procs[p.info["pid"]] = p
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if not procs:
        return None

    roots = []
    for pid, p in procs.items():
        try:
            ppid = p.info.get("ppid")
            if ppid not in procs:
                roots.append((p.info.get("create_time", 0.0), pid))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if roots:
        roots.sort()
        return roots[0][1]
    return min(procs.keys())


def find_ego_audio_service_pid(process_name: str = "ego") -> Optional[int]:
    """Find the Chromium audio.mojom.AudioService utility subprocess PID."""
    target = process_name.lower()
    target_exe = target if target.endswith(".exe") else target + ".exe"
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            name = (p.info.get("name") or "").lower()
            if name not in (target, target_exe):
                continue
            cmdline = " ".join(p.info.get("cmdline") or [])
            if "audio.mojom.AudioService" in cmdline:
                return int(p.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return None


def build_atempo_filter(playback_rate: float) -> str:
    """Build FFmpeg atempo filter chain to restore playback_rate audio to 1.0x speed."""
    if playback_rate <= 0:
        raise ValueError(f"playback_rate must be positive, got {playback_rate}")
    factor = 1.0 / float(playback_rate)
    if abs(factor - 1.0) < 1e-4:
        return ""

    stages: List[str] = []
    remaining = factor
    while remaining < 0.5:
        stages.append("atempo=0.5")
        remaining /= 0.5
    while remaining > 2.0:
        stages.append("atempo=2.0")
        remaining /= 2.0
    stages.append(f"atempo={remaining:.6f}")
    return ",".join(stages)


def normalize_audio_with_ffmpeg(
    raw_wav: Path,
    out_wav: Path,
    playback_rate: float = 1.0,
    sample_rate_out: int = 16000,
) -> Dict[str, Any]:
    """Restore speed to 1.0x via FFmpeg atempo and convert to 16kHz Mono PCM WAV."""
    raw_wav = Path(raw_wav)
    out_wav = Path(out_wav)
    if not raw_wav.exists():
        raise FileNotFoundError(f"Raw audio WAV not found: {raw_wav}")
    out_wav.parent.mkdir(parents=True, exist_ok=True)

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(raw_wav)]
    atempo = build_atempo_filter(playback_rate)
    if atempo:
        cmd.extend(["-filter:a", atempo])
    cmd.extend(["-ac", "1", "-ar", str(sample_rate_out), "-c:a", "pcm_s16le", str(out_wav)])

    t0 = time.monotonic()
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    elapsed = time.monotonic() - t0
    if res.returncode != 0 or not out_wav.exists():
        raise RuntimeError(f"FFmpeg normalization failed (rc={res.returncode}): {res.stderr}")

    info = inspect_wav(out_wav)
    info["atempo_filter"] = atempo
    info["playback_rate"] = playback_rate
    info["elapsed_sec"] = round(elapsed, 3)
    return info


def concat_wavs_with_ffmpeg(
    wav_paths: List[Path],
    out_wav: Path,
    sample_rate_out: int = 16000,
) -> Dict[str, Any]:
    """Concatenate multiple 1.0x WAV files sequentially into a single 16kHz Mono PCM WAV."""
    resolved: List[Path] = [Path(p).resolve() for p in wav_paths]
    if not resolved:
        raise ValueError("concat_wavs_with_ffmpeg requires at least one input WAV path.")
    for p in resolved:
        if not p.exists():
            raise FileNotFoundError(f"Input WAV not found for concatenation: {p}")

    parts: List[Dict[str, Any]] = []
    offset_sec = 0.0
    for p in resolved:
        p_info = inspect_wav(p)
        dur = float(p_info["duration_sec"])
        parts.append(
            {
                "path": str(p),
                "start_sec": round(offset_sec, 3),
                "duration_sec": dur,
            }
        )
        offset_sec += dur

    out_wav = Path(out_wav).resolve()
    out_wav.parent.mkdir(parents=True, exist_ok=True)

    # Guard against in-place overwrite when an input equals out_wav
    same_as_out = any(p == out_wav for p in resolved)
    tmp_out = out_wav.with_suffix(".concat.tmp.wav") if same_as_out else out_wav

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for p in resolved:
        cmd.extend(["-i", str(p)])
    in_labels = "".join(f"[{i}:a]" for i in range(len(resolved)))
    filter_complex = f"{in_labels}concat=n={len(resolved)}:v=0:a=1[out]"
    cmd.extend(
        [
            "-filter_complex",
            filter_complex,
            "-map",
            "[out]",
            "-ac",
            "1",
            "-ar",
            str(sample_rate_out),
            "-c:a",
            "pcm_s16le",
            str(tmp_out),
        ]
    )

    t0 = time.monotonic()
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    elapsed = time.monotonic() - t0
    if res.returncode != 0 or not tmp_out.exists():
        raise RuntimeError(f"FFmpeg concat failed (rc={res.returncode}): {res.stderr}")
    if same_as_out:
        tmp_out.replace(out_wav)

    info = inspect_wav(out_wav)
    info["parts"] = parts
    info["part_count"] = len(parts)
    info["elapsed_sec"] = round(elapsed, 3)
    return info


def inspect_wav(wav_path: Path) -> Dict[str, Any]:
    """Compute duration, channels, sample rate, and RMS dB of a PCM WAV file."""
    wav_path = Path(wav_path)
    with wave.open(str(wav_path), "rb") as wf:
        channels = wf.getnchannels()
        sample_rate = wf.getframerate()
        sampwidth = wf.getsampwidth()
        frames = wf.getnframes()
        raw = wf.readframes(frames)

    duration = frames / float(sample_rate) if sample_rate else 0.0
    rms_db = -120.0
    if raw and sampwidth == 2:
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
        if samples.size > 0:
            rms = float(np.sqrt(np.mean(samples * samples)))
            if rms > 1e-9:
                rms_db = 20.0 * math.log10(rms)

    return {
        "path": str(wav_path),
        "channels": channels,
        "sample_rate": sample_rate,
        "sampwidth": sampwidth,
        "frames": frames,
        "duration_sec": round(duration, 3),
        "rms_db": round(rms_db, 2),
        "bytes": wav_path.stat().st_size,
    }


class AudioRecorder:
    """Unified recorder supporting WASAPI Process Loopback and pyaudiowpatch fallback."""

    def __init__(
        self,
        out_wav: Path,
        mode: str = "process_loopback",
        bin_dir: Optional[Path] = None,
        target_process_name: str = "ego",
        pid_mode: str = "root",
        fallback_device_name: Optional[str] = None,
        max_seconds: float = 0.0,
        stop_on_silence_sec: float = 0.0,
        wait_for_audio: bool = False,
        wait_timeout_sec: float = 300.0,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        self.out_wav = Path(out_wav)
        self.requested_mode = mode
        self.active_mode: Optional[str] = None
        self.bin_dir = Path(bin_dir) if bin_dir else (SCRIPT_DIR.parent / "bin")
        self.target_process_name = target_process_name
        self.pid_mode = pid_mode
        self.fallback_device_name = fallback_device_name
        self.max_seconds = float(max_seconds)
        self.stop_on_silence_sec = float(stop_on_silence_sec)
        self.wait_for_audio = bool(wait_for_audio)
        self.wait_timeout_sec = float(wait_timeout_sec)
        self.on_event = on_event

        self._proc: Optional[subprocess.Popen[str]] = None
        self._stdout_lines: List[str] = []
        self._stdout_thread: Optional[threading.Thread] = None
        self._started_event = threading.Event()
        self._start_error: Optional[str] = None
        self._summary: Dict[str, Any] = {}

        # Device loopback fallback state
        self._fb_stop = threading.Event()
        self._fb_thread: Optional[threading.Thread] = None
        self._fb_error: Optional[str] = None

    def start(self) -> Dict[str, Any]:
        """Start audio recording, preferring WASAPI Process Loopback."""
        self.out_wav.parent.mkdir(parents=True, exist_ok=True)
        if self.requested_mode == "process_loopback":
            try:
                return self._start_process_loopback()
            except Exception as exc:
                self._start_error = str(exc)
                print(
                    f"[AudioRecorder] Process Loopback failed ({exc}); falling back to device_loopback."
                )
        return self._start_device_loopback()

    def _start_process_loopback(self) -> Dict[str, Any]:
        if self.pid_mode == "audio_service":
            pid = find_ego_audio_service_pid(self.target_process_name)
            if pid is None:
                print("[AudioRecorder] AudioService PID not found; falling back to root PID.")
                pid = find_ego_root_pid(self.target_process_name)
        else:
            pid = find_ego_root_pid(self.target_process_name)
        if pid is None:
            raise RuntimeError(f"Could not locate running process '{self.target_process_name}.exe'")

        exe_path = ensure_process_loopback_binary(self.bin_dir)
        cmd = [str(exe_path), "--pid", str(pid), "--out", str(self.out_wav)]
        if self.max_seconds > 0:
            cmd.extend(["--max-seconds", f"{self.max_seconds:.2f}"])
        if self.stop_on_silence_sec > 0:
            cmd.extend(["--stop-on-silence-sec", f"{self.stop_on_silence_sec:.2f}"])
        if self.wait_for_audio:
            cmd.append("--wait-for-audio")
            cmd.extend(["--wait-timeout-sec", f"{self.wait_timeout_sec:.2f}"])

        self._started_event.clear()
        self._stdout_lines.clear()
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )

        def _reader() -> None:
            assert self._proc is not None and self._proc.stdout is not None
            for line in self._proc.stdout:
                line = line.strip()
                if not line:
                    continue
                self._stdout_lines.append(line)
                try:
                    evt = json.loads(line)
                    et = evt.get("event")
                    if self.on_event:
                        self.on_event(evt)
                    if et in ("RECORDING_STARTED", "WAITING_FOR_AUDIO"):
                        if et == "WAITING_FOR_AUDIO":
                            print(f"[AudioRecorder] Armed & waiting for audio: {line}", flush=True)
                        self._started_event.set()
                    elif et == "AUDIO_DETECTED":
                        print(f"[AudioRecorder] Audio detected! Recording started: {line}", flush=True)
                    elif et == "WAIT_AUDIO_TIMEOUT":
                        self._summary = evt
                        self._start_error = line
                    elif evt.get("ok") is False:
                        self._start_error = line
                        self._started_event.set()
                    elif et == "RECORDING_DONE":
                        self._summary = evt
                    elif et == "SILENCE_WARNING":
                        print(f"[AudioRecorder] WARNING: Low audio level detected: {line}", flush=True)
                except json.JSONDecodeError:
                    pass
            self._started_event.set()

        self._stdout_thread = threading.Thread(target=_reader, daemon=True)
        self._stdout_thread.start()

        started = self._started_event.wait(timeout=15.0)
        if not started or self._start_error:
            self._terminate_proc()
            raise RuntimeError(
                f"ProcessLoopbackRecorder failed to start (timeout={not started}): {self._start_error}"
            )
        if self._proc.poll() is not None:
            stderr = self._proc.stderr.read() if self._proc.stderr else ""
            raise RuntimeError(
                f"ProcessLoopbackRecorder exited prematurely (rc={self._proc.returncode}): "
                f"stdout={self._stdout_lines} stderr={stderr}"
            )

        self.active_mode = "process_loopback"
        return {"mode": self.active_mode, "pid": pid, "pid_mode": self.pid_mode, "exe": str(exe_path)}

    def _start_device_loopback(self) -> Dict[str, Any]:
        import pyaudiowpatch as pyaudio

        pa = pyaudio.PyAudio()
        loopback_dev = None
        if self.fallback_device_name:
            needle = self.fallback_device_name.lower()
            for dev in pa.get_loopback_device_info_generator():
                if needle in dev["name"].lower():
                    loopback_dev = dev
                    break
        if loopback_dev is None:
            wasapi_info = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            default_speakers = pa.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
            if not default_speakers.get("isLoopbackDevice"):
                for dev in pa.get_loopback_device_info_generator():
                    if default_speakers["name"] in dev["name"]:
                        loopback_dev = dev
                        break
            else:
                loopback_dev = default_speakers

        if loopback_dev is None:
            pa.terminate()
            raise RuntimeError("No WASAPI loopback output device available.")

        channels = int(loopback_dev["maxInputChannels"])
        rate = int(loopback_dev["defaultSampleRate"])
        self._fb_stop.clear()
        self._fb_error = None
        ready_evt = threading.Event()

        def _worker() -> None:
            frames = 0
            sum_sq = 0.0
            sample_count = 0
            t_start = time.monotonic()
            stream = None
            try:
                stream = pa.open(
                    format=pyaudio.paInt16,
                    channels=channels,
                    rate=rate,
                    frames_per_buffer=1024,
                    input=True,
                    input_device_index=loopback_dev["index"],
                )
                with wave.open(str(self.out_wav), "wb") as wf:
                    wf.setnchannels(channels)
                    wf.setsampwidth(2)
                    wf.setframerate(rate)
                    ready_evt.set()
                    while not self._fb_stop.is_set():
                        if self.max_seconds > 0 and (time.monotonic() - t_start) >= self.max_seconds:
                            break
                        chunk = stream.read(1024, exception_on_overflow=False)
                        if not chunk:
                            continue
                        wf.writeframes(chunk)
                        n_frames = len(chunk) // (2 * channels)
                        frames += n_frames
                        samples = np.frombuffer(chunk, dtype=np.int16).astype(np.float64) / 32768.0
                        if samples.size > 0:
                            sum_sq += float(np.sum(samples * samples))
                            sample_count += samples.size
                if stream is not None:
                    stream.stop_stream()
                    stream.close()
                    stream = None

                duration = frames / float(rate) if rate else 0.0
                rms = math.sqrt(sum_sq / sample_count) if sample_count > 0 else 0.0
                rms_db = 20.0 * math.log10(rms) if rms > 1e-9 else -120.0
                self._summary = {
                    "ok": True,
                    "event": "RECORDING_DONE",
                    "mode": "device_loopback",
                    "device": loopback_dev["name"],
                    "frames": frames,
                    "duration_sec": round(duration, 3),
                    "rms_db": round(rms_db, 2),
                    "silent_warning": rms_db < -60.0,
                    "out": str(self.out_wav),
                }
            except Exception as exc:
                self._fb_error = str(exc)
                ready_evt.set()
            finally:
                pa.terminate()

        self._fb_thread = threading.Thread(target=_worker, daemon=True)
        self._fb_thread.start()
        ready_evt.wait(timeout=10.0)
        if self._fb_error:
            raise RuntimeError(f"device_loopback failed to start: {self._fb_error}")

        self.active_mode = "device_loopback"
        return {"mode": self.active_mode, "device": loopback_dev["name"]}

    def wait(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Wait for recorder to finish on its own (e.g. max_seconds or stop_on_silence_sec)."""
        if self.active_mode == "process_loopback" and self._proc is not None:
            try:
                self._proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                return self.stop()
            if self._stdout_thread:
                self._stdout_thread.join(timeout=3.0)
            if not self._summary and self.out_wav.exists():
                self._summary = inspect_wav(self.out_wav)
                self._summary["ok"] = self._proc.returncode == 0
            self._summary.setdefault("mode", "process_loopback")
            self._summary.setdefault("returncode", self._proc.returncode)
            self._proc = None
            return self._summary

        if self.active_mode == "device_loopback" and self._fb_thread is not None:
            self._fb_thread.join(timeout=timeout)
            if self._fb_thread.is_alive():
                return self.stop()
            if not self._summary and self.out_wav.exists():
                self._summary = inspect_wav(self.out_wav)
                self._summary["ok"] = self._fb_error is None
            self._summary.setdefault("mode", "device_loopback")
            self._fb_thread = None
            return self._summary

        return {"ok": False, "error": "Recorder was not active"}

    def stop(self, timeout: float = 15.0) -> Dict[str, Any]:
        """Gracefully stop recording and return audio summary metadata."""
        if self.active_mode == "process_loopback" and self._proc is not None:
            try:
                if self._proc.stdin and self._proc.poll() is None:
                    self._proc.stdin.write("STOP\n")
                    self._proc.stdin.flush()
            except OSError:
                pass
            try:
                self._proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self._terminate_proc()
            if self._stdout_thread:
                self._stdout_thread.join(timeout=3.0)
            if not self._summary and self.out_wav.exists():
                self._summary = inspect_wav(self.out_wav)
                self._summary["ok"] = self._proc.returncode == 0
            self._summary.setdefault("mode", "process_loopback")
            self._summary.setdefault("returncode", self._proc.returncode)
            self._proc = None
            return self._summary

        if self.active_mode == "device_loopback" and self._fb_thread is not None:
            self._fb_stop.set()
            self._fb_thread.join(timeout=timeout)
            if not self._summary and self.out_wav.exists():
                self._summary = inspect_wav(self.out_wav)
                self._summary["ok"] = self._fb_error is None
            self._summary.setdefault("mode", "device_loopback")
            self._fb_thread = None
            return self._summary

        return {"ok": False, "error": "Recorder was not active"}

    def _terminate_proc(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3.0)
            except Exception:
                self._proc.kill()

    def __enter__(self) -> "AudioRecorder":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()
