"""Chunk transcript segments with aligned slides and emit lean agent_brief.json."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from config_loader import read_json, write_json_atomic
from transcriber import format_timestamp


def slugify_korean(text: str, max_len: int = 32) -> str:
    """Create safe filename/folder slug preserving Korean, ASCII, digits, and underscores."""
    cleaned = re.sub(r'[\\/:*?"<>|\[\]()（）·,]+', " ", text or "")
    cleaned = re.sub(r"\s+", "_", cleaned.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("._")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip("._")
    return cleaned or "특강"


def build_chunks_and_brief(
    meta: Dict[str, Any],
    transcript_json: Path,
    slides_index_json: Path,
    chunks_dir: Path,
    brief_out_json: Path,
    target_minutes: int = 15,
    max_chars: int = 5000,
) -> Dict[str, Any]:
    """Split transcript into ~15min / <=5000 char chunks interleaved with aligned slides."""
    transcript = read_json(Path(transcript_json), default={"segments": []})
    slides_data = read_json(Path(slides_index_json), default={"slides": []})

    segments: List[Dict[str, Any]] = transcript.get("segments", [])
    slides: List[Dict[str, Any]] = [
        s for s in slides_data.get("slides", []) if s.get("category") != "discard_speaker_only"
    ]

    chunks_dir = Path(chunks_dir)
    chunks_dir.mkdir(parents=True, exist_ok=True)
    for old in chunks_dir.glob("chunk_*.md"):
        try:
            old.unlink()
        except OSError:
            pass

    target_sec = max(60, int(target_minutes) * 60)
    max_chars = max(500, int(max_chars))

    # Group segments by time window and char cap on clean segment boundaries
    grouped: List[List[Dict[str, Any]]] = []
    cur: List[Dict[str, Any]] = []
    cur_chars = 0
    chunk_start_sec: float = segments[0]["start"] if segments else 0.0

    for seg in segments:
        txt = (seg.get("text") or "").strip()
        if not txt:
            continue
        seg_chars = len(txt) + 10
        elapsed = float(seg["end"]) - chunk_start_sec
        if cur and (elapsed > target_sec or (cur_chars + seg_chars) > max_chars):
            grouped.append(cur)
            cur = []
            cur_chars = 0
            chunk_start_sec = float(seg["start"])
        cur.append(seg)
        cur_chars += seg_chars
    if cur:
        grouped.append(cur)

    # Align slides to chunks
    chunk_meta_list: List[Dict[str, Any]] = []
    used_slide_ids = set()

    for idx, segs in enumerate(grouped, start=1):
        c_start = float(segs[0]["start"])
        c_end = float(segs[-1]["end"])
        next_start = float(grouped[idx][0]["start"]) if idx < len(grouped) else float("inf")

        chunk_slides = [
            s
            for s in slides
            if (idx == 1 and float(s.get("video_time_sec", 0.0)) < next_start)
            or (c_start <= float(s.get("video_time_sec", 0.0)) < next_start)
        ]
        chunk_slides = [s for s in chunk_slides if s["slide_id"] not in used_slide_ids]
        for s in chunk_slides:
            used_slide_ids.add(s["slide_id"])

        # Interleave transcript and slide markers chronologically
        events: List[tuple[float, int, str]] = []
        for s in chunk_slides:
            vt = float(s.get("video_time_sec", 0.0))
            ts = format_timestamp(vt)
            ocr = (s.get("ocr_text") or "").strip()
            if s.get("needs_visual_review"):
                block = (
                    f"\n> [!figure] [{ts}] {s['slide_id']} (`visual_chart_slide` — 시각 검수 대상)\n"
                    f"> - 파일: `{s['path']}`\n"
                    f"> - 분류 근거: `{s.get('reason', '')}`\n"
                )
                if ocr:
                    indented = "\n".join(f">   {ln}" for ln in ocr.splitlines()[:25])
                    block += f"> - OCR 초벌 텍스트:\n{indented}\n"
            else:
                indented = "\n".join(f"> {ln}" for ln in ocr.splitlines()[:35]) if ocr else "> (추출 텍스트 없음)"
                block = f"\n> [!slide] [{ts}] {s['slide_id']} (`text_slide` — OCR 인라인)\n{indented}\n"
            events.append((vt, 0, block))

        for seg in segs:
            vt = float(seg["start"])
            ts = format_timestamp(vt)
            events.append((vt, 1, f"[{ts}] {seg['text']}"))

        events.sort(key=lambda x: (x[0], x[1]))

        chunk_fname = f"chunk_{idx:02d}.md"
        chunk_path = chunks_dir / chunk_fname
        course_title = (meta.get("course_title") or "").strip()
        header = [
            f"# 청크 {idx:02d} ({format_timestamp(c_start)} ~ {format_timestamp(c_end)})",
            "",
            f"- 강의 제목: {meta.get('title', '')}",
        ]
        if course_title:
            header.append(f"- 과정: {course_title}")
        header.extend([
            f"- 강사: {meta.get('speaker', '') or '미상'}",
            f"- 구간 길이: {format_timestamp(c_end - c_start)} | 전사 세그먼트: {len(segs)}개 | 정렬 슬라이드: {len(chunk_slides)}장",
            "",
            "---",
            "",
        ])
        body = "\n".join(e[2] for e in events)
        chunk_path.write_text("\n".join(header) + body + "\n", encoding="utf-8")

        chunk_meta_list.append(
            {
                "chunk_id": f"chunk_{idx:02d}",
                "path": str(chunk_path.resolve()),
                "start_sec": round(c_start, 2),
                "end_sec": round(c_end, 2),
                "start_ts": format_timestamp(c_start),
                "end_ts": format_timestamp(c_end),
                "segment_count": len(segs),
                "char_count": sum(len(s.get("text", "")) for s in segs),
                "slide_ids": [s["slide_id"] for s in chunk_slides],
            }
        )

    # Fallback if no transcript segments exist yet (still expose slides)
    if not grouped and slides:
        chunk_path = chunks_dir / "chunk_01.md"
        lines = [f"# 청크 01 (슬라이드 전용 — 전사 없음)", ""]
        for s in slides:
            ts = format_timestamp(float(s.get("video_time_sec", 0.0)))
            lines.append(f"## [{ts}] {s['slide_id']} ({s['category']})")
            lines.append(f"- 파일: `{s['path']}`")
            if s.get("ocr_text"):
                lines.append(s["ocr_text"])
            lines.append("")
        chunk_path.write_text("\n".join(lines), encoding="utf-8")
        chunk_meta_list.append(
            {
                "chunk_id": "chunk_01",
                "path": str(chunk_path.resolve()),
                "start_sec": 0.0,
                "end_sec": 0.0,
                "start_ts": "00:00",
                "end_ts": "00:00",
                "segment_count": 0,
                "char_count": 0,
                "slide_ids": [s["slide_id"] for s in slides],
            }
        )

    visual_review_slides = [
        {
            "slide_id": s["slide_id"],
            "video_time_sec": s["video_time_sec"],
            "ts": format_timestamp(float(s.get("video_time_sec", 0.0))),
            "path": s["path"],
            "filename": s["filename"],
            "reason": s.get("reason", ""),
        }
        for s in slides
        if s.get("needs_visual_review")
    ]

    ref_date = meta.get("ref_date") or datetime.now().strftime("%Y-%m-%d")
    lecture_type = meta.get("lecture_type") or "special_lecture"
    program_slug = meta.get("program_slug") or ""
    course_title = meta.get("course_title") or ""
    lecture_title = meta.get("lecture_title") or ""

    if lecture_type == "training":
        course_slug = slugify_korean(course_title or program_slug or "트레이닝", max_len=24)
        lec_slug = slugify_korean(lecture_title or meta.get("title") or "강의", max_len=28)
        suggested_md_name = f"밸리AI 트레이닝_{course_slug}_{lec_slug}_{ref_date}.md"
        suggested_attached_folder = f"밸리AI트레이닝_{course_slug}_{ref_date}"
    else:
        speaker_raw = (meta.get("speaker") or "연사").split()[0]
        speaker_slug = slugify_korean(speaker_raw, max_len=16)
        short_title = slugify_korean(meta.get("title") or "연사특강", max_len=28)
        suggested_md_name = f"밸리AI 연사특강_{ref_date}_{speaker_slug}_{short_title}.md"
        suggested_attached_folder = f"밸리AI연사특강_{speaker_slug}_{ref_date}"

    brief = {
        "lecture_type": lecture_type,
        "program_slug": program_slug,
        "course_title": course_title,
        "lecture_title": lecture_title,
        "description": meta.get("description", ""),
        "supplement": meta.get("supplement", ""),
        "lecture_id": meta.get("lecture_id", ""),
        "title": meta.get("title", ""),
        "speaker": meta.get("speaker", ""),
        "ref_date": ref_date,
        "duration_sec": meta.get("duration_sec", 0),
        "duration_hms": format_timestamp(float(meta.get("duration_sec", 0) or 0)),
        "source_url": meta.get("source_url", ""),
        "suggested_md_filename": suggested_md_name,
        "suggested_attached_folder": suggested_attached_folder,
        "stt_stats": {
            "model": transcript.get("model", ""),
            "device": transcript.get("device", ""),
            "compute_type": transcript.get("compute_type", ""),
            "audio_duration_sec": transcript.get("audio_duration_sec", 0),
            "elapsed_sec": transcript.get("elapsed_sec", 0),
            "rtf": transcript.get("rtf", 0),
            "char_count": transcript.get("char_count", 0),
        },
        "slide_stats": slides_data.get("counts", {}),
        "chunks": chunk_meta_list,
        "visual_review_slides": visual_review_slides,
        "note_draft_path": str((Path(brief_out_json).parent / "note_draft.md").resolve()),
    }
    write_json_atomic(Path(brief_out_json), brief)
    return brief
