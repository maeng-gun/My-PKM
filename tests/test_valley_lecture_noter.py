"""Unit tests for the deterministic Valley AI lecture noter pipeline."""

from __future__ import annotations

import json
import math
import subprocess
import sys
import wave
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / ".agents" / "skills" / "valley_lecture_noter" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from audio_recorder import (  # noqa: E402
    build_atempo_filter,
    ensure_process_loopback_binary,
    inspect_wav,
    normalize_audio_with_ffmpeg,
)
from browser_controller import extract_lecture_id, find_duplicate_lecture  # noqa: E402
from chunk_packager import build_chunks_and_brief, slugify_korean  # noqa: E402
from obsidian_exporter import (  # noqa: E402
    export_lecture_note,
    optimize_png,
    resolve_non_colliding_path,
    strip_yaml_frontmatter,
)
from slide_deduper import classify_slide, process_slides  # noqa: E402
from transcriber import load_pcm16_wav_as_float32  # noqa: E402


def _make_sine_wav(path: Path, duration_sec: float = 2.0, sample_rate: int = 48000, channels: int = 2) -> None:
    """Create a synthetic PCM 16-bit WAV file containing a 440Hz sine tone."""
    n_frames = int(duration_sec * sample_rate)
    t = np.arange(n_frames, dtype=np.float64) / sample_rate
    mono = (0.3 * np.sin(2 * math.pi * 440.0 * t) * 32767.0).astype(np.int16)
    if channels == 2:
        data = np.column_stack((mono, mono)).ravel()
    else:
        data = mono
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(data.tobytes())


def test_process_loopback_binary_builds_and_prints_help(tmp_path: Path) -> None:
    exe = ensure_process_loopback_binary(tmp_path / "bin", force_rebuild=True)
    assert exe.exists()
    res = subprocess.run([str(exe), "--help"], capture_output=True, text=True, timeout=15)
    assert res.returncode == 0
    assert "ProcessLoopbackRecorder.exe" in res.stdout
    assert "--wait-for-audio" in res.stdout
    assert "--stop-on-silence-sec" in res.stdout


def test_atempo_filter_chain_and_ffmpeg_normalization(tmp_path: Path) -> None:
    assert build_atempo_filter(1.0) == ""
    assert build_atempo_filter(1.25) == "atempo=0.800000"
    assert build_atempo_filter(1.5) == "atempo=0.666667"
    assert "atempo=0.5" in build_atempo_filter(2.5)

    # 2.0s audio recorded at 1.25x represents 2.5s of original 1.0x audio
    raw_wav = tmp_path / "raw_125x.wav"
    out_wav = tmp_path / "norm_1x_16k.wav"
    _make_sine_wav(raw_wav, duration_sec=2.0, sample_rate=48000, channels=2)

    info = normalize_audio_with_ffmpeg(raw_wav, out_wav, playback_rate=1.25, sample_rate_out=16000)
    assert out_wav.exists()
    assert info["sample_rate"] == 16000
    assert info["channels"] == 1
    assert abs(info["duration_sec"] - 2.5) < 0.15
    assert info["rms_db"] > -20.0

    # Verify inspect_wav agrees
    checked = inspect_wav(out_wav)
    assert checked["sample_rate"] == 16000
    assert checked["channels"] == 1


def test_slide_deduper_ignores_bottom_bar_and_classifies(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw_frames"
    raw_dir.mkdir()
    slides_dir = tmp_path / "slides"
    manifest = tmp_path / "frames_manifest.jsonl"
    out_json = tmp_path / "slides_index.json"

    # Frame 1: dark speaker-like background
    f1 = np.full((360, 640, 3), 35, dtype=np.uint8)
    cv2.circle(f1, (320, 160), 70, (120, 130, 150), -1)
    # Frame 2: same as Frame 1 except bottom 10% player progress bar changed
    f2 = f1.copy()
    cv2.rectangle(f2, (0, 330), (420, 355), (255, 255, 255), -1)
    # Frame 3: white text slide
    f3 = np.full((360, 640, 3), 248, dtype=np.uint8)
    cv2.putText(f3, "Quarterly Outlook", (40, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (20, 20, 20), 3)
    # Frame 4: white chart slide with gridlines + colorful plot line
    f4 = np.full((360, 640, 3), 250, dtype=np.uint8)
    for y in range(60, 290, 30):
        cv2.line(f4, (60, y), (580, y), (80, 80, 80), 2)
    for x in range(60, 590, 80):
        cv2.line(f4, (x, 60), (x, 280), (80, 80, 80), 2)
    cv2.rectangle(f4, (100, 120), (200, 270), (220, 40, 40), -1)
    cv2.rectangle(f4, (260, 90), (360, 270), (40, 180, 40), -1)

    p1, p2, p3, p4 = raw_dir / "f1.png", raw_dir / "f2.png", raw_dir / "f3.png", raw_dir / "f4.png"
    for p, img in [(p1, f1), (p2, f2), (p3, f3), (p4, f4)]:
        cv2.imwrite(str(p), img)

    rows = [
        {"frame_idx": 0, "video_time_sec": 0.0, "path": str(p1)},
        {"frame_idx": 1, "video_time_sec": 10.0, "path": str(p2)},
        {"frame_idx": 2, "video_time_sec": 20.0, "path": str(p3)},
        {"frame_idx": 3, "video_time_sec": 30.0, "path": str(p4)},
    ]
    manifest.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    # Deterministic mock OCR keyed by slide brightness
    def fake_ocr(img: np.ndarray) -> str:
        mean_val = float(np.mean(img))
        if mean_val < 100:
            return "밸리AI"  # speaker-only
        if np.any((img[:, :, 0] > 200) & (img[:, :, 2] < 60)):
            return "매출 추이 2024 120억 2025 180억 2026 240억 YoY +33% 15% 22% 30% 45%"
        return "AI 반도체 투자 전략 핵심 요약: CAPEX 확대와 수율 개선이 실적의 핵심 변수입니다."

    res = process_slides(
        manifest_path=manifest,
        slides_dir=slides_dir,
        out_index_json=out_json,
        ocr_fn=fake_ocr,
    )
    # Frame 2 must be deduped against Frame 1 (bottom bar ignored)
    assert res["total_raw_frames"] == 4
    assert res["unique_slides"] == 3
    cats = [s["category"] for s in res["slides"]]
    assert cats == ["discard_speaker_only", "text_slide", "visual_chart_slide"]
    assert res["slides"][2]["needs_visual_review"] is True


def test_classify_slide_rules() -> None:
    cat1, rev1, _ = classify_slide("안녕하세요", {"light_ratio": 0.1, "hv_lines": 0, "color_plot_ratio": 0.0, "edge_density": 0.03})
    assert (cat1, rev1) == ("discard_speaker_only", False)

    cat2, rev2, _ = classify_slide(
        "금리 인하 사이클의 핵심은 실질금리 하락 속도와 고용 둔화 폭입니다.",
        {"light_ratio": 0.8, "hv_lines": 2, "color_plot_ratio": 0.0, "edge_density": 0.05},
    )
    assert (cat2, rev2) == ("text_slide", False)

    cat3, rev3, _ = classify_slide(
        "2023 100 2024 125 2025 160 2026 210 12% 18% 24% 31%",
        {"light_ratio": 0.7, "hv_lines": 14, "color_plot_ratio": 0.06, "edge_density": 0.11},
    )
    assert (cat3, rev3) == ("visual_chart_slide", True)


def test_chunk_packager_boundaries_and_slide_alignment(tmp_path: Path) -> None:
    segments = [
        {"start": i * 30.0, "end": (i + 1) * 30.0, "text": f"세그먼트 {i}: " + ("내용" * 60)}
        for i in range(10)
    ]
    tr_json = tmp_path / "transcript.json"
    tr_json.write_text(json.dumps({"model": "medium", "segments": segments, "char_count": 1200}, ensure_ascii=False), encoding="utf-8")

    sl_json = tmp_path / "slides_index.json"
    sl_json.write_text(
        json.dumps(
            {
                "counts": {"discard_speaker_only": 1, "text_slide": 1, "visual_chart_slide": 1},
                "slides": [
                    {"slide_id": "slide_001", "filename": "slide_001_000m00s.png", "path": "C:/a.png", "video_time_sec": 0.0, "category": "discard_speaker_only", "needs_visual_review": False, "ocr_text": ""},
                    {"slide_id": "slide_002", "filename": "slide_002_000m45s.png", "path": "C:/b.png", "video_time_sec": 45.0, "category": "text_slide", "needs_visual_review": False, "ocr_text": "텍스트 장표 내용"},
                    {"slide_id": "slide_003", "filename": "slide_003_003m30s.png", "path": "C:/c.png", "video_time_sec": 210.0, "category": "visual_chart_slide", "needs_visual_review": True, "ocr_text": "차트 수치", "reason": "chart"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    meta = {
        "lecture_id": "abc123",
        "title": "AI 생태계와 반도체 산업",
        "speaker": "권오상 회계사",
        "ref_date": "2026-12-09",
        "duration_sec": 300,
        "source_url": "https://www.valley.town/neuron-club/special-lectures/abc123",
    }

    brief = build_chunks_and_brief(
        meta=meta,
        transcript_json=tr_json,
        slides_index_json=sl_json,
        chunks_dir=tmp_path / "chunks",
        brief_out_json=tmp_path / "agent_brief.json",
        target_minutes=15,
        max_chars=600,
    )
    assert len(brief["chunks"]) >= 2
    assert len(brief["visual_review_slides"]) == 1
    assert brief["visual_review_slides"][0]["slide_id"] == "slide_003"
    assert brief["suggested_md_filename"].startswith("밸리AI 연사특강_2026-12-09_권오상_")
    # Speaker-only slide must not appear in chunks
    all_chunk_text = "\n".join(Path(c["path"]).read_text(encoding="utf-8") for c in brief["chunks"])
    assert "slide_001" not in all_chunk_text
    assert "slide_002" in all_chunk_text
    assert "slide_003" in all_chunk_text


def test_duplicate_url_detection_yaml_and_body(tmp_path: Path) -> None:
    d_inbox = tmp_path / "inbox"
    d_310 = tmp_path / "310"
    d_inbox.mkdir()
    d_310.mkdir()

    url1 = "https://www.valley.town/neuron-club/special-lectures/6b1919893447c238b709bedf"
    url2 = "https://www.valley.town/neuron-club/special-lectures/deadbeef1234567890"

    (d_inbox / "n1.md").write_text(f"# 노트\n- **원문링크**: {url1}\n", encoding="utf-8")
    (d_310 / "n2.md").write_text(f"---\nsource_url: \"{url2}\"\n---\n본문\n", encoding="utf-8")

    assert extract_lecture_id(url1) == "6b1919893447c238b709bedf"
    assert find_duplicate_lecture(url1 + "?tab=info", [d_inbox, d_310]) is not None
    assert find_duplicate_lecture(url2, [d_inbox, d_310]) is not None
    assert find_duplicate_lecture("https://www.valley.town/neuron-club/special-lectures/nonexistent", [d_inbox, d_310]) is None


def test_obsidian_exporter_collision_png_limit_and_no_frontmatter(tmp_path: Path) -> None:
    work = tmp_path / "work" / "lec1"
    slides_dir = work / "slides"
    slides_dir.mkdir(parents=True)
    inbox = tmp_path / "vault" / "000. Inbox"
    attached = tmp_path / "vault" / "900. config" / "910. Attached"
    inbox.mkdir(parents=True)
    attached.mkdir(parents=True)

    # Generate noisy large PNG (> 500KB uncompressed) to prove optimizer shrinks it <= 500KB
    rng = np.random.default_rng(42)
    noisy = rng.integers(0, 256, size=(1200, 1920, 3), dtype=np.uint8)
    src_png = slides_dir / "slide_001_000m10s.png"
    Image.fromarray(noisy).save(src_png, format="PNG")

    opt_check = optimize_png(src_png, tmp_path / "opt_test.png", max_width=1600, max_kb=500)
    assert opt_check["bytes"] <= 500 * 1024

    # Prepare work metadata and draft containing YAML frontmatter (exporter must strip it!)
    (work / "agent_brief.json").write_text(
        json.dumps(
            {
                "lecture_id": "lec1",
                "title": "테스트 특강/제목: 샘플",
                "speaker": "홍길동 회계사",
                "ref_date": "2026-12-19",
                "suggested_md_filename": "밸리AI 연사특강_2026-12-19_홍길동_테스트.md",
                "suggested_attached_folder": "밸리AI연사특강_홍길동_2026-12-19",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (work / "slides_index.json").write_text(
        json.dumps(
            {
                "slides": [
                    {
                        "slide_id": "slide_001",
                        "filename": "slide_001_000m10s.png",
                        "path": str(src_png),
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    draft = work / "note_draft.md"
    draft.write_text(
        "---\norigin: source\n---\n\n# 밸리AI 연사특강 (2026-12-19)\n\n![[slide_001_000m10s.png]]\n",
        encoding="utf-8",
    )
    # Create raw temp WAV to verify cleanup
    (work / "audio_raw.wav").write_bytes(b"RIFF0000")

    # First export
    r1 = export_lecture_note(
        work_dir=work,
        inbox_dir=inbox,
        attached_root=attached,
        vault_root=tmp_path / "vault",
        run_linter=False,
        keep_artifacts=True,
    )
    out1 = Path(r1["output_md"])
    assert out1.exists()
    content1 = out1.read_text(encoding="utf-8")
    assert not content1.startswith("---")
    assert r1["optimized_images"][0]["bytes"] <= 500 * 1024

    # Second export must NOT overwrite; should become _v2
    r2 = export_lecture_note(
        work_dir=work,
        inbox_dir=inbox,
        attached_root=attached,
        vault_root=tmp_path / "vault",
        run_linter=False,
        keep_artifacts=False,
    )
    out2 = Path(r2["output_md"])
    assert out2.name.endswith("_v2.md")
    assert not (work / "audio_raw.wav").exists()

    assert strip_yaml_frontmatter("---\na: 1\n---\n\nHello") == "Hello"
    assert "/" not in slugify_korean("A/B:C*D")
    assert resolve_non_colliding_path(inbox, out1.name).name.endswith("_v3.md")


def test_load_pcm16_wav_as_float32_and_empty_guard(tmp_path: Path) -> None:
    wav_path = tmp_path / "tone_16k.wav"
    _make_sine_wav(wav_path, duration_sec=0.5, sample_rate=16000, channels=1)
    arr, sr = load_pcm16_wav_as_float32(wav_path)
    assert sr == 16000
    assert arr.dtype == np.float32
    assert arr.ndim == 1
    assert arr.shape[0] == 8000
    assert float(np.max(np.abs(arr))) > 0.2

    empty_wav = tmp_path / "empty_16k.wav"
    with wave.open(str(empty_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"")
    with pytest.raises(RuntimeError, match="0 samples"):
        load_pcm16_wav_as_float32(empty_wav)
