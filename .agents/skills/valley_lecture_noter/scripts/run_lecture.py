#!/usr/bin/env python
"""Deterministic end-to-end runner (Stage 1 -> 2 -> 3 -> 3.5) for Valley AI lectures."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Tuple

import psutil

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from audio_recorder import AudioRecorder, concat_wavs_with_ffmpeg, normalize_audio_with_ffmpeg  # noqa: E402
from browser_controller import (  # noqa: E402
    detect_lecture_type,
    extract_lecture_id,
    find_duplicate_lecture,
    finish_task_space,
    inspect_lecture,
    probe_open_lecture_tab,
    run_play_and_capture,
    start_user_space_playback,
    stop_user_space_playback,
)
from chunk_packager import build_chunks_and_brief  # noqa: E402
from config_loader import StateManager, get_resolved_paths, load_config, read_json, write_json_atomic  # noqa: E402
from slide_deduper import process_slides  # noqa: E402
from transcriber import build_initial_prompt, create_transcriber, save_transcript_outputs  # noqa: E402


def _get_self_family_pids() -> set[int]:
    """Return PIDs belonging to this Python invocation (launcher, self, children) to avoid self-deadlock."""
    ignore = {os.getpid()}
    try:
        parent = psutil.Process(os.getppid())
        ignore.add(parent.pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        pass
    try:
        for child in psutil.Process(os.getpid()).children(recursive=True):
            ignore.add(child.pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    return ignore


def _find_active_background_stt(
    work_root: Path,
    current_lecture_id: str,
    ignore_pids: set[int],
) -> Optional[Tuple[Optional[int], str]]:
    """Detect active STT via work/.stt.lock or legacy pre-lock run_lecture.py processes."""
    lock_path = work_root / ".stt.lock"
    if lock_path.exists():
        lock_data = read_json(lock_path, default={})
        lock_pid = lock_data.get("pid")
        lock_lec = str(lock_data.get("lecture_id") or "unknown")
        if isinstance(lock_pid, int) and lock_pid not in ignore_pids and psutil.pid_exists(lock_pid):
            return (lock_pid, lock_lec)
        # Stale lock from dead process
        try:
            lock_path.unlink()
        except OSError:
            pass

    # Legacy pre-lock active STT detection (catches run_lecture.py already running Stage 3)
    pending_stt_lectures = []
    if work_root.exists():
        for entry in work_root.iterdir():
            if not entry.is_dir() or entry.name == current_lecture_id:
                continue
            st = read_json(entry / "state.json", default={})
            stages = st.get("stages") or {}
            cap_done = (stages.get("stage2_capture") or {}).get("status") == "done"
            stt_done = (stages.get("stage3_stt") or {}).get("status") == "done"
            if cap_done and not stt_done:
                pending_stt_lectures.append(entry.name)

    if pending_stt_lectures:
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                pid = int(proc.info["pid"])
                if pid in ignore_pids:
                    continue
                name = (proc.info.get("name") or "").lower()
                if "python" not in name:
                    continue
                cmdline = " ".join(proc.info.get("cmdline") or [])
                if "run_lecture.py" not in cmdline:
                    continue
                # Ignore any run_lecture.py still recording audio (has ProcessLoopbackRecorder.exe child)
                is_recording = False
                try:
                    for ch in proc.children(recursive=True):
                        if "processloopbackrecorder" in (ch.name() or "").lower():
                            is_recording = True
                            break
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
                if not is_recording:
                    return (pid, ",".join(pending_stt_lectures))
            except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
                continue

    return None


@contextmanager
def _acquire_stt_slot(work_root: Path, lecture_id: str) -> Iterator[None]:
    """Serialize Stage 3 Whisper STT across concurrent run_lecture.py invocations."""
    work_root = Path(work_root)
    work_root.mkdir(parents=True, exist_ok=True)
    lock_path = work_root / ".stt.lock"
    self_pid = os.getpid()
    ignore_pids = _get_self_family_pids()

    last_log_t = 0.0
    while True:
        blocker = _find_active_background_stt(work_root, lecture_id, ignore_pids)
        if blocker is None:
            break
        b_pid, b_lec = blocker
        now = time.monotonic()
        if now - last_log_t >= 30.0:
            print(
                f"[Stage 3 STT] Waiting for active background STT process "
                f"(PID={b_pid}, lecture={b_lec}) to finish...",
                flush=True,
            )
            last_log_t = now
        time.sleep(15.0)

    write_json_atomic(
        lock_path,
        {
            "pid": self_pid,
            "lecture_id": lecture_id,
            "started_at": datetime.now().isoformat(timespec="seconds"),
        },
    )
    try:
        yield
    finally:
        try:
            if lock_path.exists():
                cur = read_json(lock_path, default={})
                if cur.get("pid") == self_pid:
                    lock_path.unlink()
        except OSError:
            pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Valley AI lecture deterministic pipeline (Stage 1-3.5)")
    parser.add_argument("--url", default=None, help="Explicit Valley AI special-lectures detail URL")
    parser.add_argument("--pick-latest", action="store_true", help="If URL is list page, pick latest lecture automatically")
    parser.add_argument("--rate", type=float, default=None, help="Playback rate override (e.g. 1.0, 1.25)")
    parser.add_argument("--test-seconds", type=int, default=0, help="Capture only first N video seconds (smoke test)")
    parser.add_argument("--start-at", type=float, default=0.0, help="Start playback at N seconds")
    parser.add_argument("--capture-interval", type=int, default=None, help="Frame capture interval in seconds")
    parser.add_argument("--resume", default=None, help="Resume from existing work/<lecture_id> directory")
    parser.add_argument("--work-id", default=None, help="Custom work subdirectory name (useful for benchmarks)")
    parser.add_argument("--model", default=None, help="Whisper model override (e.g. large-v3-turbo, medium, small)")
    parser.add_argument("--audio-mode", choices=["process_loopback", "device_loopback"], default=None)
    parser.add_argument("--audio-pid-mode", choices=["root", "audio_service"], default=None)
    parser.add_argument("--slides-dir", default=None, help="Optional folder of user-supplied slide images (PNG/JPG)")
    parser.add_argument("--playback-mode", choices=["wait_for_audio", "user_space_handoff", "isolated_space"], default=None)
    parser.add_argument("--wait-timeout-sec", type=float, default=None, help="Max seconds to wait for user Play in wait_for_audio mode")
    parser.add_argument("--capture-screenshots", action="store_true", help="Enable screenshot capture (non-DRM pages only)")
    parser.add_argument("--force", action="store_true", help="Bypass duplicate lecture check in Obsidian vault")
    parser.add_argument("--skip-slides", action="store_true", help="Skip slide deduplication/OCR stage")
    parser.add_argument("--retranscribe-only", action="store_true", help="Re-run Stage 3 STT & Stage 3.5 on existing audio")
    parser.add_argument("--keep-artifacts", action="store_true", help="Hint stored in state.json to keep temp WAVs")
    parser.add_argument("--duration-override", type=int, default=0, help="Override video duration in seconds (e.g. multi-part autoplay capture)")
    parser.add_argument("--stop-on-silence-sec", type=float, default=None, help="Override continuous silence seconds before auto-stopping recording")
    parser.add_argument("--prepend-audio", nargs="+", default=None, help="Existing 1.0x WAV file(s) to prepend before newly captured audio prior to STT")
    parser.add_argument("--title-override", default=None, help="Override lecture title (e.g. combined multi-part title)")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    cfg = load_config()
    paths = get_resolved_paths(cfg)
    bcfg = cfg.get("browser", {})
    acfg = cfg.get("audio", {})
    scfg = cfg.get("slides", {})
    stt_cfg = cfg.get("stt", {})
    ccfg = cfg.get("chunking", {})

    task_space_name = bcfg.get("task_space_name", "valley-lecture-noter")
    playback_rate = float(args.rate if args.rate is not None else bcfg.get("playback_rate", 1.25))
    capture_interval = int(args.capture_interval if args.capture_interval is not None else bcfg.get("capture_interval_sec", 10))
    audio_mode = args.audio_mode or acfg.get("mode", "process_loopback")
    audio_pid_mode = args.audio_pid_mode or acfg.get("pid_mode", "root")
    capture_screenshots = bool(args.capture_screenshots or bcfg.get("capture_screenshots", False))
    playback_mode = args.playback_mode or bcfg.get("playback_mode", "wait_for_audio")
    wait_timeout_sec = float(args.wait_timeout_sec if args.wait_timeout_sec is not None else acfg.get("wait_timeout_sec", 300.0))
    default_stop_silence = float(acfg.get("stop_on_silence_sec", 25.0))
    prepend_paths = [Path(p).resolve() for p in (args.prepend_audio or [])]
    for pp in prepend_paths:
        if not pp.exists():
            raise FileNotFoundError(f"--prepend-audio file not found: {pp}")

    lecture_work_dir: Optional[Path] = None
    state: Optional[StateManager] = None
    meta: Dict[str, Any] = {}
    used_space = False

    try:
        # ── Resume path ──────────────────────────────────────────────
        if args.resume:
            lecture_work_dir = Path(args.resume).resolve()
            if not lecture_work_dir.exists():
                raise FileNotFoundError(f"Resume directory does not exist: {lecture_work_dir}")
            state = StateManager(lecture_work_dir)
            meta = read_json(lecture_work_dir / "meta.json")
            if not meta:
                raise RuntimeError(f"Missing meta.json in {lecture_work_dir}")
            print(f"[Resume] Loaded work dir: {lecture_work_dir} | title={meta.get('title')}")
            if args.retranscribe_only:
                state.data.get("stages", {}).pop("stage3_stt", None)
                state.data.get("stages", {}).pop("stage3_5_chunks", None)
                state.save()
        else:
            # ── Stage 1: Probe URL / Inspect Metadata / Duplicate Check ──
            target_url = args.url
            if not target_url:
                print("[Stage 1] Probing open ego-browser user tabs for Valley AI lectures/training...")
                probe = probe_open_lecture_tab(
                    lecture_url_pattern=bcfg.get("lecture_url_pattern", "valley.town/neuron-club/special-lectures/"),
                    training_url_pattern=bcfg.get("training_url_pattern", "valley.town/training/"),
                )
                sel = probe.get("selected")
                if not sel:
                    print("[Stage 1] No open Valley AI tab found. Using special-lectures list URL.")
                    target_url = bcfg.get("lecture_list_url", "https://www.valley.town/neuron-club/special-lectures")
                else:
                    target_url = sel["url"]
                    print(
                        f"[Stage 1] Detected open tab: {target_url} "
                        f"(type={sel.get('lectureType') or '-'}, detail={sel.get('isDetailPage')})"
                    )

            used_space = True
            meta = inspect_lecture(
                url=target_url,
                task_space_name=task_space_name,
                list_url=bcfg.get("lecture_list_url", "https://www.valley.town/neuron-club/special-lectures"),
                pick_latest=args.pick_latest,
            )
            if meta.get("error") == "LIST_PAGE_ONLY":
                items = meta.get("available_lectures") or meta.get("availableLectures") or []
                print("[Stage 1] Currently on list/catalog page (not a lecture detail URL). Available items:")
                for item in items[:20]:
                    ltype = item.get("lectureType") or "special_lecture"
                    prog = item.get("programSlug") or "-"
                    print(f"  - [{ltype}/{prog}] {item.get('lectureId')}: {item.get('text')} | {item.get('url')}")
                print("Re-run with --url <DETAIL_URL> or --pick-latest.")
                return 4

            lecture_id = args.work_id or meta.get("lecture_id") or extract_lecture_id(meta.get("source_url", "")) or f"lec_{int(time.time())}"
            meta["lecture_id"] = meta.get("lecture_id") or lecture_id
            meta["lecture_type"] = meta.get("lecture_type") or detect_lecture_type(meta.get("source_url", ""))
            if not meta.get("ref_date"):
                meta["ref_date"] = datetime.now().strftime("%Y-%m-%d")
                meta["ref_date_source"] = "captured_date"
            else:
                meta["ref_date_source"] = "published_date"
            if args.title_override:
                meta["title"] = args.title_override
                if meta.get("lecture_type") == "training" and " — " in args.title_override:
                    meta["lecture_title"] = args.title_override.split(" — ", 1)[1].strip()
                else:
                    meta["lecture_title"] = args.title_override
            if args.duration_override > 0:
                meta["capture_duration_override_sec"] = int(args.duration_override)

            lecture_work_dir = paths["work_dir"] / lecture_id
            lecture_work_dir.mkdir(parents=True, exist_ok=True)
            state = StateManager(lecture_work_dir)

            if not args.force:
                dup = find_duplicate_lecture(meta["source_url"], paths["duplicate_scan_dirs"])
                if dup:
                    print(f"[Stage 1] DUPLICATE DETECTED: already archived at {dup[0]} (matched: {dup[1]})")
                    print("Use --force to re-process anyway.")
                    return 5

            write_json_atomic(lecture_work_dir / "meta.json", meta)
            state.set_artifact("meta_json", str((lecture_work_dir / "meta.json").resolve()))
            state.set_artifact("keep_artifacts", bool(args.keep_artifacts))
            state.mark_done(
                "stage1_meta",
                lecture_type=meta.get("lecture_type"),
                program_slug=meta.get("program_slug") or "",
                source_url=meta["source_url"],
                title=meta.get("title"),
                duration_sec=meta.get("duration_sec"),
            )
            print(
                f"[Stage 1] OK | type={meta.get('lecture_type')} | program={meta.get('program_slug') or '-'} | "
                f"id={meta['lecture_id']} | title={meta.get('title')} | "
                f"speaker={meta.get('speaker') or '미상'} | date={meta.get('ref_date') or '미상'} ({meta.get('ref_date_source')}) | "
                f"duration={meta.get('duration_sec')}s | bitmovin={meta.get('has_bitmovin_container')}"
            )

        assert lecture_work_dir is not None and state is not None
        raw_wav = lecture_work_dir / "audio_raw.wav"
        norm_wav = lecture_work_dir / "audio_1x_16k.wav"
        raw_frames_dir = lecture_work_dir / "raw_frames"
        manifest_path = lecture_work_dir / "frames_manifest.jsonl"
        slides_dir = lecture_work_dir / "slides"
        slides_index_json = lecture_work_dir / "slides_index.json"
        transcript_json = lecture_work_dir / "transcript.json"
        transcript_txt = lecture_work_dir / "transcript_raw.txt"
        chunks_dir = lecture_work_dir / "chunks"
        brief_json = lecture_work_dir / "agent_brief.json"

        # ── Stage 2: Playback + Audio Capture ───────────────────────
        if not state.is_done("stage2_capture"):
            print(
                f"[Stage 2] Starting capture | playback_mode={playback_mode} | rate={playback_rate}x | "
                f"test_seconds={args.test_seconds or 'full'} | audio_mode={audio_mode}"
            )
            rec_start_info: Dict[str, Any] = {}
            rec_stop_info: Dict[str, Any] = {}

            if playback_mode == "wait_for_audio" and not capture_screenshots:
                # Close isolated inspect TaskSpace FIRST so user's Space 0 is never touched or muted
                if used_space:
                    fin = finish_task_space(task_space_name)
                    used_space = False
                    print(f"[Browser] Closed isolated inspect TaskSpace '{task_space_name}': {fin.get('ok')}", flush=True)

                duration_total = int(args.duration_override) if args.duration_override > 0 else int(meta.get("duration_sec") or 0)
                if args.test_seconds > 0:
                    target_wall_sec = (args.test_seconds / max(0.5, playback_rate)) + 1.0
                    stop_silence_sec = 0.0
                else:
                    rem_video = max(60.0, float(duration_total) - float(args.start_at)) if duration_total > 0 else 10800.0
                    margin_sec = 90.0 if args.duration_override > 0 else 45.0
                    target_wall_sec = (rem_video / max(0.5, playback_rate)) + margin_sec
                    stop_silence_sec = (
                        float(args.stop_on_silence_sec)
                        if args.stop_on_silence_sec is not None
                        else default_stop_silence
                    )

                extra_training_hint = ""
                if meta.get("lecture_type") == "training":
                    if args.duration_override > 0 or prepend_paths:
                        extra_training_hint = "        (연속 녹음(자동재생 ON) + 이전 파트 병합 모드 — 시작할 파트의 00:00 처음부터 재생해 주세요.)\n"
                    else:
                        extra_training_hint = "        (기존 시청 이력이 있으면 00:00 처음으로 되감고, 자동재생은 꺼 주세요.)\n"
                print(
                    "\n" + "=" * 72 + "\n"
                    f"[READY] ego-lite Space 0에서 특강 영상을 {playback_rate}x 배속으로 재생(▶)해 주세요!\n"
                    f"        (탭 음소거 아이콘이 있으면 해제해 주세요. 소리 감지 시 자동 녹음을 시작합니다.)\n"
                    f"{extra_training_hint}"
                    f"        대상: {meta.get('title', '')}\n"
                    f"        녹음 목표: {target_wall_sec:.1f}초 | 대기 타임아웃: {wait_timeout_sec:.0f}초 | 자동종료 무음: {stop_silence_sec:.0f}초\n"
                    + "=" * 72,
                    flush=True,
                )

                recorder = AudioRecorder(
                    out_wav=raw_wav,
                    mode=audio_mode,
                    bin_dir=paths["bin_dir"],
                    target_process_name=acfg.get("target_process_name", "ego"),
                    pid_mode=audio_pid_mode,
                    fallback_device_name=acfg.get("fallback_device_name"),
                    max_seconds=target_wall_sec,
                    stop_on_silence_sec=stop_silence_sec,
                    wait_for_audio=True,
                    wait_timeout_sec=wait_timeout_sec,
                )
                t_rec0 = time.monotonic()
                rec_start_info = recorder.start()
                print(f"[Stage 2] AudioRecorder armed: {rec_start_info}", flush=True)
                rec_stop_info = recorder.wait(timeout=wait_timeout_sec + target_wall_sec + 30.0)
                print(f"[Stage 2] AudioRecorder finished: {rec_stop_info}", flush=True)

                if not rec_stop_info.get("ok") or int(rec_stop_info.get("frames") or 0) <= 0:
                    raise RuntimeError(f"Audio capture failed or timed out: {rec_stop_info}")

                used_rate = float(playback_rate)
                start_vtime = float(args.start_at)
                cap_done = {
                    "playback_mode": "wait_for_audio",
                    "start_video_time_sec": start_vtime,
                    "actual_playback_rate": used_rate,
                    "wall_elapsed_sec": round(time.monotonic() - t_rec0, 2),
                }
            elif playback_mode == "user_space_handoff" and not capture_screenshots:
                # Close isolated inspect space first so only Space 0 holds the temp lecture tab
                if used_space:
                    fin = finish_task_space(task_space_name)
                    used_space = False
                    print(f"[Browser] Closed isolated inspect TaskSpace '{task_space_name}': {fin.get('ok')}")

                duration_total = int(meta.get("duration_sec") or 0)
                if args.test_seconds > 0:
                    target_wall_sec = (args.test_seconds / max(0.5, playback_rate)) + 1.5
                    stop_silence_sec = 0.0
                else:
                    rem_video = max(60.0, float(duration_total) - float(args.start_at)) if duration_total > 0 else 10800.0
                    target_wall_sec = (rem_video / max(0.5, playback_rate)) + 45.0
                    stop_silence_sec = 25.0

                play_info = start_user_space_playback(
                    url=meta["source_url"],
                    playback_rate=playback_rate,
                    start_at_sec=args.start_at,
                )
                print(f"[Stage 2] USER_SPACE_HANDOFF started (UNMUTED): {play_info}")
                used_rate = float(play_info.get("actual_playback_rate") or playback_rate)
                start_vtime = float(play_info.get("start_video_time_sec") or args.start_at)
                space_id = int(play_info.get("spaceId", 0))
                temp_label = play_info.get("tempTabLabel")
                restore_url = play_info.get("originalUrl") if play_info.get("usedExistingUserTab") else None

                recorder = AudioRecorder(
                    out_wav=raw_wav,
                    mode=audio_mode,
                    bin_dir=paths["bin_dir"],
                    target_process_name=acfg.get("target_process_name", "ego"),
                    pid_mode=audio_pid_mode,
                    fallback_device_name=acfg.get("fallback_device_name"),
                    max_seconds=target_wall_sec,
                    stop_on_silence_sec=stop_silence_sec,
                )
                t_rec0 = time.monotonic()
                stop_info: Dict[str, Any] = {}
                try:
                    rec_start_info = recorder.start()
                    print(f"[Stage 2] AudioRecorder started (max={target_wall_sec:.1f}s): {rec_start_info}")
                    rec_stop_info = recorder.wait(timeout=target_wall_sec + 30.0)
                    print(f"[Stage 2] AudioRecorder finished: {rec_stop_info}")
                finally:
                    if recorder.active_mode is not None and not rec_stop_info:
                        rec_stop_info = recorder.stop()
                    stop_info = stop_user_space_playback(space_id, temp_label, restore_url=restore_url)
                    print(f"[Stage 2] USER_SPACE_HANDOFF stopped & restored: {stop_info}")

                cap_done = {
                    "playback_mode": "user_space_handoff",
                    "space_id": space_id,
                    "start_video_time_sec": start_vtime,
                    "end_video_time_sec": (stop_info.get("data") or {}).get("end_video_time_sec"),
                    "actual_playback_rate": used_rate,
                    "wall_elapsed_sec": round(time.monotonic() - t_rec0, 2),
                    "audio_decoded_bytes_end": (stop_info.get("data") or {}).get("audio_decoded_bytes"),
                }
            else:
                used_space = True
                recorder = AudioRecorder(
                    out_wav=raw_wav,
                    mode=audio_mode,
                    bin_dir=paths["bin_dir"],
                    target_process_name=acfg.get("target_process_name", "ego"),
                    pid_mode=audio_pid_mode,
                    fallback_device_name=acfg.get("fallback_device_name"),
                )
                actual_rate_holder = {"rate": playback_rate, "start_video_time": args.start_at}

                def _on_play_started(evt: Dict[str, Any]) -> None:
                    actual_rate_holder["rate"] = float(evt.get("playback_rate") or playback_rate)
                    actual_rate_holder["start_video_time"] = float(evt.get("video_time") or 0.0)
                    info = recorder.start()
                    rec_start_info.update(info)
                    print(f"[Stage 2] PLAYBACK_STARTED evt={evt} | AudioRecorder={info}")

                def _on_capture_done(evt: Dict[str, Any]) -> None:
                    print(f"[Stage 2] CAPTURE_DONE evt={evt}")

                try:
                    cap_res = run_play_and_capture(
                        url=meta["source_url"],
                        raw_frames_dir=raw_frames_dir,
                        manifest_path=manifest_path,
                        playback_rate=playback_rate,
                        capture_interval_sec=capture_interval,
                        buffering_timeout_sec=int(bcfg.get("buffering_timeout_sec", 90)),
                        test_seconds=args.test_seconds,
                        start_at_sec=args.start_at,
                        duration_fallback_sec=int(meta.get("duration_sec") or 0),
                        task_space_name=task_space_name,
                        capture_screenshots=capture_screenshots,
                        on_playback_started=_on_play_started,
                        on_capture_done=_on_capture_done,
                    )
                finally:
                    if recorder.active_mode is not None:
                        rec_stop_info = recorder.stop()
                        print(f"[Stage 2] Audio stopped: {rec_stop_info}")

                cap_done = cap_res["capture_done"]
                used_rate = float(cap_done.get("actual_playback_rate") or actual_rate_holder["rate"])
                start_vtime = float(cap_done.get("start_video_time_sec") or actual_rate_holder["start_video_time"])

            if prepend_paths:
                part_norm_wav = lecture_work_dir / "audio_part_1x_16k.wav"
                print(f"[Stage 3A] Normalizing newly captured part via FFmpeg (rate={used_rate}x -> 1.0x, 16kHz Mono)...")
                part_norm_info = normalize_audio_with_ffmpeg(
                    raw_wav=raw_wav,
                    out_wav=part_norm_wav,
                    playback_rate=used_rate,
                    sample_rate_out=int(acfg.get("sample_rate_out", 16000)),
                )
                print(f"[Stage 3A] Concatenating {len(prepend_paths) + 1} audio part(s) into {norm_wav.name}...")
                concat_info = concat_wavs_with_ffmpeg(
                    wav_paths=[*prepend_paths, part_norm_wav],
                    out_wav=norm_wav,
                    sample_rate_out=int(acfg.get("sample_rate_out", 16000)),
                )
                meta["concat_parts"] = concat_info["parts"]
                meta["duration_sec"] = int(round(concat_info["duration_sec"]))
                write_json_atomic(lecture_work_dir / "meta.json", meta)
                norm_info = concat_info
                state.set_artifact("audio_part_1x_16k_wav", str(part_norm_wav.resolve()))
                state.set_artifact("concat_parts", concat_info["parts"])
                print(f"[Stage 3A] Merged WAV ready: {norm_info} (part_norm={part_norm_info['duration_sec']}s)")
            else:
                print(f"[Stage 3A] Normalizing audio via FFmpeg (rate={used_rate}x -> 1.0x, 16kHz Mono)...")
                norm_info = normalize_audio_with_ffmpeg(
                    raw_wav=raw_wav,
                    out_wav=norm_wav,
                    playback_rate=used_rate,
                    sample_rate_out=int(acfg.get("sample_rate_out", 16000)),
                )
                print(f"[Stage 3A] Normalized WAV ready: {norm_info}")

            state.set_artifact("audio_raw_wav", str(raw_wav.resolve()))
            state.set_artifact("audio_1x_16k_wav", str(norm_wav.resolve()))
            state.set_artifact("frames_manifest", str(manifest_path.resolve()))
            state.set_artifact("start_video_time_sec", start_vtime)
            state.set_artifact("actual_playback_rate", used_rate)
            state.mark_done(
                "stage2_capture",
                audio_start=rec_start_info,
                audio_stop=rec_stop_info,
                norm_info=norm_info,
                capture_done=cap_done,
            )
        else:
            print("[Stage 2] Already done (skipping capture).")

        # Close isolated TaskSpace right after Stage 2 finishes so user isn't bothered
        if used_space:
            fin = finish_task_space(task_space_name)
            used_space = False
            print(f"[Browser] Closed isolated TaskSpace '{task_space_name}': {fin.get('ok')}")

        # ── Stage 3B: Optional manual --slides-dir or captured frames ──
        if args.slides_dir:
            import json as _json

            user_slides = Path(args.slides_dir).resolve()
            if not user_slides.exists():
                raise FileNotFoundError(f"User slides directory not found: {user_slides}")
            exts = {".png", ".jpg", ".jpeg", ".webp"}
            img_files = sorted(p for p in user_slides.iterdir() if p.is_file() and p.suffix.lower() in exts)
            manifest_rows = [
                {"frame_idx": idx, "video_time_sec": float(idx * 10), "path": str(p.resolve())}
                for idx, p in enumerate(img_files)
            ]
            manifest_path.write_text(
                "\n".join(_json.dumps(r, ensure_ascii=False) for r in manifest_rows) + ("\n" if manifest_rows else ""),
                encoding="utf-8",
            )
            state.data.get("stages", {}).pop("stage3_slides", None)
            state.data.get("stages", {}).pop("stage3_5_chunks", None)
            print(f"[Stage 3B] Loaded {len(img_files)} user-supplied slide image(s) from {user_slides}")

        if not args.skip_slides and not state.is_done("stage3_slides"):
            print("[Stage 3B] Deduplicating frames & running RapidOCR classification (0 LLM tokens)...")
            slide_res = process_slides(
                manifest_path=manifest_path,
                slides_dir=slides_dir,
                out_index_json=slides_index_json,
                phash_threshold=int(scfg.get("phash_threshold", 8)),
                ssim_threshold=float(scfg.get("ssim_threshold", 0.92)),
                control_bar_crop_ratio=float(scfg.get("control_bar_crop_ratio", 0.12)) if not args.slides_dir else 0.0,
                min_ocr_chars=int(scfg.get("min_ocr_chars", 15)),
            )
            state.set_artifact("slides_index_json", str(slides_index_json.resolve()))
            state.mark_done(
                "stage3_slides",
                total_raw_frames=slide_res["total_raw_frames"],
                unique_slides=slide_res["unique_slides"],
                counts=slide_res["counts"],
            )
            print(
                f"[Stage 3B] Slides OK | raw={slide_res['total_raw_frames']} -> "
                f"unique={slide_res['unique_slides']} | counts={slide_res['counts']}"
            )
        elif args.skip_slides:
            print("[Stage 3B] Skipped (--skip-slides).")
        else:
            print("[Stage 3B] Already done (skipping slides).")

        # ── Stage 3 STT: Local faster-whisper (serialized across concurrent runs) ──
        if not state.is_done("stage3_stt"):
            model_name = args.model or stt_cfg.get("model", "large-v3-turbo")
            with _acquire_stt_slot(paths["work_dir"], lecture_work_dir.name):
                print(f"[Stage 3 STT] Transcribing with faster-whisper model='{model_name}'...", flush=True)
                prompt = build_initial_prompt(
                    title=meta.get("title", ""),
                    speaker=meta.get("speaker", ""),
                    domain_glossary=stt_cfg.get("domain_glossary", []),
                )
                transcriber = create_transcriber(stt_cfg, model_override=model_name)
                start_vtime = float(state.get_artifact("start_video_time_sec", 0.0) or 0.0)
                transcript = transcriber.transcribe(
                    audio_wav=norm_wav,
                    language="ko",
                    initial_prompt=prompt,
                    offset_sec=start_vtime,
                )
            save_transcript_outputs(transcript, transcript_json, transcript_txt)
            state.set_artifact("transcript_json", str(transcript_json.resolve()))
            state.set_artifact("transcript_txt", str(transcript_txt.resolve()))
            state.mark_done(
                "stage3_stt",
                model=transcript["model"],
                device=transcript["device"],
                compute_type=transcript["compute_type"],
                audio_duration_sec=transcript["audio_duration_sec"],
                elapsed_sec=transcript["elapsed_sec"],
                rtf=transcript["rtf"],
                segment_count=transcript["segment_count"],
                char_count=transcript["char_count"],
            )
            print(
                f"[Stage 3 STT] OK | model={transcript['model']} | audio={transcript['audio_duration_sec']}s | "
                f"elapsed={transcript['elapsed_sec']}s | RTF={transcript['rtf']} | "
                f"segments={transcript['segment_count']} | chars={transcript['char_count']}"
            )
        else:
            print("[Stage 3 STT] Already done (skipping transcription).")

        # ── Stage 3.5: Chunk Packaging & agent_brief.json ───────────
        if not state.is_done("stage3_5_chunks"):
            print("[Stage 3.5] Packaging aligned transcript+slide chunks & agent_brief.json...")
            brief = build_chunks_and_brief(
                meta=meta,
                transcript_json=transcript_json,
                slides_index_json=slides_index_json,
                chunks_dir=chunks_dir,
                brief_out_json=brief_json,
                target_minutes=int(ccfg.get("target_minutes", 15)),
                max_chars=int(ccfg.get("max_chars", 5000)),
            )
            state.set_artifact("agent_brief_json", str(brief_json.resolve()))
            state.mark_done(
                "stage3_5_chunks",
                chunk_count=len(brief["chunks"]),
                visual_review_count=len(brief["visual_review_slides"]),
            )
            print(
                f"[Stage 3.5] OK | chunks={len(brief['chunks'])} | "
                f"visual_review_slides={len(brief['visual_review_slides'])} | brief={brief_json}"
            )
        else:
            print("[Stage 3.5] Already done.")

        print("\n=== PIPELINE READY FOR AGY STAGE 4 ===")
        print(f"BRIEF_JSON: {brief_json.resolve()}")
        print(f"WORK_DIR:   {lecture_work_dir.resolve()}")
        return 0

    finally:
        if used_space:
            try:
                finish_task_space(task_space_name)
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
