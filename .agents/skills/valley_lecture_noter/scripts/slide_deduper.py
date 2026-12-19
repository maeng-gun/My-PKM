"""Deterministic slide deduplication, speaker-only filtering, and RapidOCR classification."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import cv2
import imagehash
import numpy as np
from PIL import Image

from config_loader import write_json_atomic


def _format_mmss_file(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    m, s = divmod(sec, 60)
    return f"{m:03d}m{s:02d}s"


def _crop_mask_area(img_bgr: np.ndarray, control_bar_crop_ratio: float = 0.12) -> np.ndarray:
    """Exclude bottom player control bar so progress bar updates do not trigger false transitions."""
    h = img_bgr.shape[0]
    keep_h = max(1, int(h * (1.0 - max(0.0, min(0.35, control_bar_crop_ratio)))))
    return img_bgr[:keep_h, :]


def compute_phash(img_bgr: np.ndarray, control_bar_crop_ratio: float = 0.12) -> imagehash.ImageHash:
    """Compute perceptual hash on the masked frame region."""
    cropped = _crop_mask_area(img_bgr, control_bar_crop_ratio)
    rgb = cv2.cvtColor(cropped, cv2.COLOR_BGR2RGB)
    return imagehash.phash(Image.fromarray(rgb))


def compute_ssim_gray(
    img_a_bgr: np.ndarray,
    img_b_bgr: np.ndarray,
    control_bar_crop_ratio: float = 0.12,
) -> float:
    """Fast OpenCV grayscale SSIM on masked downscaled frames (no scikit-image dependency)."""
    a = _crop_mask_area(img_a_bgr, control_bar_crop_ratio)
    b = _crop_mask_area(img_b_bgr, control_bar_crop_ratio)
    target_w, target_h = 320, 180
    ga = cv2.resize(cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), (target_w, target_h)).astype(np.float64)
    gb = cv2.resize(cv2.cvtColor(b, cv2.COLOR_BGR2GRAY), (target_w, target_h)).astype(np.float64)

    c1 = (0.01 * 255) ** 2
    c2 = (0.03 * 255) ** 2
    mu_a = cv2.GaussianBlur(ga, (11, 11), 1.5)
    mu_b = cv2.GaussianBlur(gb, (11, 11), 1.5)
    mu_a_sq = mu_a * mu_a
    mu_b_sq = mu_b * mu_b
    mu_ab = mu_a * mu_b

    sigma_a_sq = cv2.GaussianBlur(ga * ga, (11, 11), 1.5) - mu_a_sq
    sigma_b_sq = cv2.GaussianBlur(gb * gb, (11, 11), 1.5) - mu_b_sq
    sigma_ab = cv2.GaussianBlur(ga * gb, (11, 11), 1.5) - mu_ab

    num = (2 * mu_ab + c1) * (2 * sigma_ab + c2)
    den = (mu_a_sq + mu_b_sq + c1) * (sigma_a_sq + sigma_b_sq + c2)
    ssim_map = num / (den + 1e-12)
    return float(np.mean(ssim_map))


def _load_image_unicode(path: Path) -> Optional[np.ndarray]:
    """Read image safely even when path contains Korean/Unicode characters on Windows."""
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        if data.size == 0:
            return None
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    except Exception:
        return None


def _compute_visual_features(img_bgr: np.ndarray, control_bar_crop_ratio: float = 0.12) -> Dict[str, float]:
    """Compute lightweight canvas/chart geometry metrics for slide classification."""
    cropped = _crop_mask_area(img_bgr, control_bar_crop_ratio)
    gray = cv2.cvtColor(cropped, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(cropped, cv2.COLOR_BGR2HSV)

    # White/light presentation slide canvas ratio
    light_ratio = float(np.mean((gray > 210) & (hsv[:, :, 1] < 45)))
    # Dark slide canvas ratio (e.g. dark finance chart theme)
    dark_flat_ratio = float(np.mean(gray < 45))
    edges = cv2.Canny(gray, 60, 150)
    edge_density = float(np.mean(edges > 0))

    # Straight axis/table line detection via HoughLinesP
    lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=80, minLineLength=60, maxLineGap=10)
    h_or_v_lines = 0
    if lines is not None:
        for ln in lines.reshape(-1, 4):
            dx = abs(int(ln[2]) - int(ln[0]))
            dy = abs(int(ln[3]) - int(ln[1]))
            if dy <= 4 and dx >= 60:
                h_or_v_lines += 1
            elif dx <= 4 and dy >= 60:
                h_or_v_lines += 1

    # Colorful plot series signal (high saturation distinct pixels)
    color_plot_ratio = float(np.mean((hsv[:, :, 1] > 110) & (hsv[:, :, 2] > 70)))

    return {
        "light_ratio": round(light_ratio, 4),
        "dark_flat_ratio": round(dark_flat_ratio, 4),
        "edge_density": round(edge_density, 4),
        "hv_lines": int(h_or_v_lines),
        "color_plot_ratio": round(color_plot_ratio, 4),
    }


def classify_slide(
    ocr_text: str,
    features: Dict[str, float],
    min_ocr_chars: int = 15,
) -> Tuple[str, bool, str]:
    """Classify slide into discard_speaker_only, text_slide, or visual_chart_slide.

    Returns:
        (category, needs_visual_review, reason)
    """
    compact = re.sub(r"\s+", "", ocr_text or "")
    ocr_len = len(compact)
    num_hits = len(re.findall(r"\d+(?:[.,]\d+)?%?", ocr_text or ""))
    has_chart_keywords = bool(
        re.search(r"(차트|그래프|추이|비중|점유율|억|조원|달러|%|bps|YoY|QoQ|Q[1-4]|20\d{2})", ocr_text or "")
    )
    light_ratio = float(features.get("light_ratio", 0.0))
    hv_lines = int(features.get("hv_lines", 0))
    color_plot = float(features.get("color_plot_ratio", 0.0))
    edge_density = float(features.get("edge_density", 0.0))

    # Speaker-only webcam frame: very little text, no slide canvas or grid/chart structure
    if ocr_len < min_ocr_chars and hv_lines < 6 and light_ratio < 0.45:
        return ("discard_speaker_only", False, f"low_ocr({ocr_len})_no_slide_canvas")

    # Visual chart / complex table slide detection
    is_chart_geometry = hv_lines >= 10 or (light_ratio >= 0.30 and color_plot >= 0.025 and num_hits >= 3)
    is_dense_table = num_hits >= 8 and hv_lines >= 6
    is_plot_with_numbers = has_chart_keywords and num_hits >= 5 and (hv_lines >= 4 or color_plot >= 0.015)

    if is_chart_geometry or is_dense_table or is_plot_with_numbers:
        reason = f"chart_or_table(hv={hv_lines},nums={num_hits},color={color_plot:.3f},light={light_ratio:.2f})"
        return ("visual_chart_slide", True, reason)

    if ocr_len < min_ocr_chars and edge_density < 0.08:
        return ("discard_speaker_only", False, f"minimal_content(ocr={ocr_len})")

    return ("text_slide", False, f"text_slide(ocr={ocr_len},nums={num_hits})")


def _default_rapid_ocr() -> Callable[[np.ndarray], str]:
    from rapidocr import RapidOCR

    engine = RapidOCR()

    def _run(img_bgr: np.ndarray) -> str:
        out = engine(img_bgr)
        txts = getattr(out, "txts", None)
        if txts:
            return "\n".join(str(t).strip() for t in txts if str(t).strip())
        # Fallback if older tuple format is returned
        if isinstance(out, tuple) and out and isinstance(out[0], list):
            lines = []
            for item in out[0]:
                if len(item) >= 2 and item[1]:
                    lines.append(str(item[1]).strip())
            return "\n".join(lines)
        return ""

    return _run


def load_frames_manifest(manifest_path: Path) -> List[Dict[str, Any]]:
    """Read frames_manifest.jsonl into ordered list."""
    frames: List[Dict[str, Any]] = []
    if not manifest_path.exists():
        return frames
    with manifest_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                frames.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    frames.sort(key=lambda r: (r.get("video_time_sec", 0.0), r.get("frame_idx", 0)))
    return frames


def process_slides(
    manifest_path: Path,
    slides_dir: Path,
    out_index_json: Path,
    phash_threshold: int = 8,
    ssim_threshold: float = 0.92,
    control_bar_crop_ratio: float = 0.12,
    min_ocr_chars: int = 15,
    ocr_fn: Optional[Callable[[np.ndarray], str]] = None,
) -> Dict[str, Any]:
    """Deduplicate raw frames, run RapidOCR, filter speaker-only frames, and classify slides."""
    frames = load_frames_manifest(Path(manifest_path))
    slides_dir = Path(slides_dir)
    slides_dir.mkdir(parents=True, exist_ok=True)
    # Clear old selected slides when re-running cleanly
    for old in slides_dir.glob("slide_*.png"):
        try:
            old.unlink()
        except OSError:
            pass

    selected_raw: List[Dict[str, Any]] = []
    last_img: Optional[np.ndarray] = None
    last_hash: Optional[imagehash.ImageHash] = None

    for rec in frames:
        fpath = Path(rec.get("path", ""))
        if not fpath.exists():
            continue
        img = _load_image_unicode(fpath)
        if img is None:
            continue
        cur_hash = compute_phash(img, control_bar_crop_ratio)
        keep = False
        phash_dist = 64
        ssim_val = 0.0
        if last_img is None or last_hash is None:
            keep = True
        else:
            phash_dist = int(cur_hash - last_hash)
            ssim_val = compute_ssim_gray(last_img, img, control_bar_crop_ratio)
            if phash_dist > phash_threshold or ssim_val < ssim_threshold:
                keep = True
        if keep:
            selected_raw.append(
                {
                    "rec": rec,
                    "img": img,
                    "src_path": fpath,
                    "phash_dist": phash_dist,
                    "ssim": round(ssim_val, 4),
                }
            )
            last_img = img
            last_hash = cur_hash

    runner = ocr_fn if ocr_fn is not None else (_default_rapid_ocr() if selected_raw else None)

    slides: List[Dict[str, Any]] = []
    counts = {"discard_speaker_only": 0, "text_slide": 0, "visual_chart_slide": 0}
    for idx, item in enumerate(selected_raw, start=1):
        rec = item["rec"]
        vtime = float(rec.get("video_time_sec", 0.0))
        slide_id = f"slide_{idx:03d}"
        dest_name = f"{slide_id}_{_format_mmss_file(vtime)}.png"
        dest_path = slides_dir / dest_name
        shutil.copy2(item["src_path"], dest_path)

        ocr_text = ""
        if runner is not None:
            try:
                ocr_text = runner(item["img"]) or ""
            except Exception as exc:
                ocr_text = f"[OCR_ERROR: {exc}]"

        features = _compute_visual_features(item["img"], control_bar_crop_ratio)
        category, needs_review, reason = classify_slide(ocr_text, features, min_ocr_chars=min_ocr_chars)
        counts[category] = counts.get(category, 0) + 1

        slides.append(
            {
                "slide_id": slide_id,
                "filename": dest_name,
                "path": str(dest_path.resolve()),
                "video_time_sec": round(vtime, 2),
                "phash_dist_from_prev": item["phash_dist"],
                "ssim_from_prev": item["ssim"],
                "category": category,
                "needs_visual_review": needs_review,
                "reason": reason,
                "ocr_char_count": len(re.sub(r"\s+", "", ocr_text)),
                "ocr_text": ocr_text.strip(),
                "features": features,
            }
        )

    result = {
        "total_raw_frames": len(frames),
        "unique_slides": len(slides),
        "counts": counts,
        "slides": slides,
    }
    write_json_atomic(Path(out_index_json), result)
    return result
