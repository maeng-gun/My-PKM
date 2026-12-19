#!/usr/bin/env python
"""Deterministic end-to-end runner (Stage 1 -> 2 -> 3 -> 3.5) for Valley AI lectures."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from audio_recorder import AudioRecorder, normalize_audio_with_ffmpeg  # noqa: E402
from browser_controller import (  # noqa: E402
    extract_lecture_id,
    find_duplicate_lecture,
    finish_task_space,
    inspect_lecture,
    probe_open_lecture_tab,
    run_play_and_capture,
)
from chunk_packager import build_chunks_and_brief  # noqa: E402
from config_loader import StateManager, get_resolved_paths, load_config, read_json, write_json_atomic  # noqa: E402
from slide_deduper import process_slides  # noqa: E402
from transcriber import build_initial_prompt, create_transcriber, save_transcript_outputs  # noqa: E402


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
    parser.add_argument("--force", action="store_true", help="Bypass duplicate lecture check in Obsidian vault")
    parser.add_argument("--skip-slides", action="store_true", help="Skip slide deduplication/OCR stage")
    parser.add_argument("--retranscribe-only", action="store_true", help="Re-run Stage 3 STT & Stage 3.5 on existing audio")
    parser.add_argument("--keep-artifacts", action="store_true", help="Hint stored in state.json to keep temp WAVs")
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
                print("[Stage 1] Probing open ego-browser user tabs for Valley AI special-lectures...")
                probe = probe_open_lecture_tab(bcfg.get("lecture_url_pattern", "valley.town/neuron-club/special-lectures/"))
                sel = probe.get("selected")
                if not sel:
                    print("[Stage 1] No open Valley AI tab found. Using special-lectures list URL.")
                    target_url = bcfg.get("lecture_list_url", "https://www.valley.town/neuron-club/special-lectures")
                else:
                    target_url = sel["url"]
                    print(f"[Stage 1] Detected open tab: {target_url} (detail={sel.get('isDetailPage')})")

            used_space = True
            meta = inspect_lecture(
                url=target_url,
                task_space_name=task_space_name,
                list_url=bcfg.get("lecture_list_url", "https://www.valley.town/neuron-club/special-lectures"),
                pick_latest=args.pick_latest,
            )
            if meta.get("error") == "LIST_PAGE_ONLY":
                print("[Stage 1] Currently on list page (not a lecture detail URL). Available lectures:")
                for item in meta.get("available_lectures", [])[:10]:
                    print(f"  - {item['lectureId']}: {item['text']} | {item['url']}")
                print("Re-run with --url <DETAIL_URL> or --pick-latest.")
                return 4

            lecture_id = args.work_id or meta.get("lecture_id") or extract_lecture_id(meta.get("source_url", "")) or f"lec_{int(time.time())}"
            meta["lecture_id"] = meta.get("lecture_id") or lecture_id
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
                source_url=meta["source_url"],
                title=meta.get("title"),
                duration_sec=meta.get("duration_sec"),
            )
            print(
                f"[Stage 1] OK | id={meta['lecture_id']} | title={meta.get('title')} | "
                f"speaker={meta.get('speaker') or '미상'} | date={meta.get('ref_date') or '미상'} | "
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

        # ── Stage 2: Playback + Concurrent Audio & Slide Capture ────
        if not state.is_done("stage2_capture"):
            print(
                f"[Stage 2] Starting capture | rate={playback_rate}x | "
                f"test_seconds={args.test_seconds or 'full'} | audio_mode={audio_mode}"
            )
            used_space = True
            recorder = AudioRecorder(
                out_wav=raw_wav,
                mode=audio_mode,
                bin_dir=paths["bin_dir"],
                target_process_name=acfg.get("target_process_name", "ego"),
                fallback_device_name=acfg.get("fallback_device_name"),
            )
            rec_start_info: Dict[str, Any] = {}
            rec_stop_info: Dict[str, Any] = {}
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
                    on_playback_started=_on_play_started,
                    on_capture_done=_on_capture_done,
                )
            finally:
                if recorder.active_mode is not None:
                    rec_stop_info = recorder.stop()
                    print(f"[Stage 2] Audio stopped: {rec_stop_info}")

            used_rate = float(cap_res["capture_done"].get("actual_playback_rate") or actual_rate_holder["rate"])
            start_vtime = float(cap_res["capture_done"].get("start_video_time_sec") or actual_rate_holder["start_video_time"])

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
                capture_done=cap_res["capture_done"],
            )
        else:
            print("[Stage 2] Already done (skipping capture).")

        # Close isolated TaskSpace right after Stage 2 finishes so user isn't bothered
        if used_space:
            fin = finish_task_space(task_space_name)
            used_space = False
            print(f"[Browser] Closed isolated TaskSpace '{task_space_name}': {fin.get('ok')}")

        # ── Stage 3B: Deterministic Slide Deduplication + RapidOCR ──
        if not args.skip_slides and not state.is_done("stage3_slides"):
            print("[Stage 3B] Deduplicating frames & running RapidOCR classification (0 LLM tokens)...")
            slide_res = process_slides(
                manifest_path=manifest_path,
                slides_dir=slides_dir,
                out_index_json=slides_index_json,
                phash_threshold=int(scfg.get("phash_threshold", 8)),
                ssim_threshold=float(scfg.get("ssim_threshold", 0.92)),
                control_bar_crop_ratio=float(scfg.get("control_bar_crop_ratio", 0.12)),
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

        # ── Stage 3 STT: Local faster-whisper ───────────────────────
        if not state.is_done("stage3_stt"):
            model_name = args.model or stt_cfg.get("model", "large-v3-turbo")
            print(f"[Stage 3 STT] Transcribing with faster-whisper model='{model_name}'...")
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
