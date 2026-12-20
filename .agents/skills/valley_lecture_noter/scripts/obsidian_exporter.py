#!/usr/bin/env python
"""Optimize selected slide PNGs, export frontmatter-free note to 000. Inbox, lint & clean up."""

from __future__ import annotations

import argparse
from datetime import datetime
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from chunk_packager import slugify_korean  # noqa: E402
from config_loader import REPO_ROOT, get_resolved_paths, load_config, read_json  # noqa: E402

EMBED_RE = re.compile(r"!\[\[([^\]|]+?)(?:\|[^\]]*)?\]\]")


def strip_yaml_frontmatter(md_text: str) -> str:
    """Ensure 000. Inbox note has no YAML frontmatter (delegated to pkm-manager compile)."""
    m = re.match(r"^---\r?\n.*?\r?\n---(?:\r?\n)+", md_text, re.DOTALL)
    if m:
        return md_text[m.end():].lstrip()
    return md_text


def optimize_png(
    src_path: Path,
    dst_path: Path,
    max_width: int = 1600,
    max_kb: int = 500,
) -> Dict[str, Any]:
    """Resize/compress slide PNG so output is sharp and <= max_kb."""
    src_path = Path(src_path)
    dst_path = Path(dst_path)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    max_bytes = int(max_kb) * 1024

    with Image.open(src_path) as im:
        im = im.convert("RGB")
        if im.width > max_width:
            ratio = max_width / float(im.width)
            new_h = max(1, int(round(im.height * ratio)))
            im = im.resize((max_width, new_h), Image.Resampling.LANCZOS)

        # First attempt: lossless RGB PNG with maximum optimize
        im.save(dst_path, format="PNG", optimize=True, compress_level=9)
        method = "rgb_opt"

        # Second attempt: 256-color adaptive palette (excellent for slides/charts)
        if dst_path.stat().st_size > max_bytes:
            pal = im.quantize(colors=256, method=Image.Quantize.MEDIANCUT)
            pal.save(dst_path, format="PNG", optimize=True, compress_level=9)
            method = "palette_256"

        # Third attempt: 128-color palette
        if dst_path.stat().st_size > max_bytes:
            pal = im.quantize(colors=128, method=Image.Quantize.MEDIANCUT)
            pal.save(dst_path, format="PNG", optimize=True, compress_level=9)
            method = "palette_128"

        # Final fallback: progressive width shrink with 128-color palette
        cur_w = im.width
        while dst_path.stat().st_size > max_bytes and cur_w > 720:
            cur_w = int(cur_w * 0.85)
            ratio = cur_w / float(im.width)
            resized = im.resize((cur_w, max(1, int(round(im.height * ratio)))), Image.Resampling.LANCZOS)
            pal = resized.quantize(colors=128, method=Image.Quantize.MEDIANCUT)
            pal.save(dst_path, format="PNG", optimize=True, compress_level=9)
            method = f"palette_128_w{cur_w}"

        with Image.open(dst_path) as check:
            out_w, out_h = check.size

    return {
        "src": str(src_path),
        "dst": str(dst_path),
        "width": out_w,
        "height": out_h,
        "bytes": dst_path.stat().st_size,
        "kb": round(dst_path.stat().st_size / 1024.0, 1),
        "method": method,
    }


def resolve_non_colliding_path(target_dir: Path, filename: str, overwrite: bool = False) -> Path:
    """Append _v2, _v3... if a file with the same name already exists."""
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    base_path = target_dir / filename
    if overwrite or not base_path.exists():
        return base_path
    stem = base_path.stem
    suffix = base_path.suffix
    ver = 2
    while True:
        cand = target_dir / f"{stem}_v{ver}{suffix}"
        if not cand.exists():
            return cand
        ver += 1


def export_lecture_note(
    work_dir: Path,
    draft_md_path: Optional[Path] = None,
    inbox_dir: Optional[Path] = None,
    attached_root: Optional[Path] = None,
    vault_root: Optional[Path] = None,
    output_filename: Optional[str] = None,
    attached_folder: Optional[str] = None,
    slides_map: Optional[Dict[str, str]] = None,
    max_width: int = 1600,
    max_kb: int = 500,
    overwrite: bool = False,
    run_linter: bool = True,
    keep_artifacts: bool = False,
) -> Dict[str, Any]:
    """Export agy-synthesized draft markdown and referenced slide PNGs to Obsidian vault."""
    work_dir = Path(work_dir).resolve()
    draft_path = Path(draft_md_path) if draft_md_path else (work_dir / "note_draft.md")
    if not draft_path.exists():
        raise FileNotFoundError(f"Draft markdown not found: {draft_path}")

    brief = read_json(work_dir / "agent_brief.json")
    meta = read_json(work_dir / "meta.json")
    slides_index = read_json(work_dir / "slides_index.json", default={"slides": []})

    cfg = load_config()
    paths = get_resolved_paths(cfg)
    inbox_dir = Path(inbox_dir) if inbox_dir else paths["inbox_dir"]
    attached_root = Path(attached_root) if attached_root else paths["attached_dir"]
    vault_root = Path(vault_root) if vault_root else paths["vault_root"]

    raw_md = draft_path.read_text(encoding="utf-8")
    clean_md = strip_yaml_frontmatter(raw_md)

    # Determine output filename and attached folder
    ref_date = brief.get("ref_date") or meta.get("ref_date") or datetime.now().strftime("%Y-%m-%d")
    lecture_type = brief.get("lecture_type") or meta.get("lecture_type") or "special_lecture"
    if lecture_type == "training":
        course_title = brief.get("course_title") or meta.get("course_title") or ""
        program_slug = brief.get("program_slug") or meta.get("program_slug") or ""
        lecture_title = brief.get("lecture_title") or meta.get("lecture_title") or ""
        course_slug = slugify_korean(course_title or program_slug or "트레이닝", max_len=24)
        lec_slug = slugify_korean(lecture_title or brief.get("title") or meta.get("title") or "강의", max_len=28)
        default_md_name = f"밸리AI 트레이닝_{course_slug}_{lec_slug}_{ref_date}.md"
        default_att_folder = f"밸리AI트레이닝_{course_slug}_{ref_date}"
    else:
        speaker_raw = (brief.get("speaker") or meta.get("speaker") or "연사").split()[0]
        speaker_slug = slugify_korean(speaker_raw, max_len=16)
        short_title = slugify_korean(brief.get("title") or meta.get("title") or "연사특강", max_len=28)
        default_md_name = f"밸리AI 연사특강_{ref_date}_{speaker_slug}_{short_title}.md"
        default_att_folder = f"밸리AI연사특강_{speaker_slug}_{ref_date}"

    md_filename = output_filename or brief.get("suggested_md_filename") or default_md_name
    if not md_filename.lower().endswith(".md"):
        md_filename += ".md"
    att_folder_name = attached_folder or brief.get("suggested_attached_folder") or default_att_folder

    # Build lookup table for slides in work/<id>/slides/
    lookup: Dict[str, Path] = {}
    for s in slides_index.get("slides", []):
        p = Path(s["path"])
        if p.exists():
            lookup[s["filename"]] = p
            lookup[s["slide_id"]] = p
            lookup[p.stem] = p
    if slides_map:
        for dst_name, src in slides_map.items():
            sp = Path(src)
            if sp.exists():
                lookup[dst_name] = sp

    # Find embedded PNG references and copy/optimize them into 910. Attached/<folder>/
    embedded_names = EMBED_RE.findall(clean_md)
    optimized_images: List[Dict[str, Any]] = []
    missing_images: List[str] = []
    seen_targets = set()
    target_att_dir = attached_root / att_folder_name

    for ref_name in embedded_names:
        ref_clean = ref_name.strip()
        if not ref_clean.lower().endswith(".png"):
            continue
        if ref_clean in seen_targets:
            continue
        seen_targets.add(ref_clean)

        src_img: Optional[Path] = lookup.get(ref_clean) or lookup.get(Path(ref_clean).stem)
        if src_img is None:
            cand = work_dir / "slides" / ref_clean
            if cand.exists():
                src_img = cand
        if src_img is None:
            missing_images.append(ref_clean)
            continue

        dst_img = target_att_dir / ref_clean
        opt = optimize_png(src_img, dst_img, max_width=max_width, max_kb=max_kb)
        optimized_images.append(opt)

    if missing_images:
        raise FileNotFoundError(f"Embedded slide PNG(s) could not be found in work dir: {missing_images}")

    final_md_path = resolve_non_colliding_path(inbox_dir, md_filename, overwrite=overwrite)
    final_md_path.write_text(clean_md, encoding="utf-8")

    # Optionally run vault_linter.py
    linter_result: Dict[str, Any] = {"ran": False}
    linter_script = REPO_ROOT / ".agents" / "skills" / "pkm_manager" / "scripts" / "vault_linter.py"
    if run_linter and linter_script.exists():
        cmd = [
            sys.executable,
            str(linter_script),
            "--vault",
            str(vault_root),
            "--include-inbox",
            "--check-images",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        linter_result = {
            "ran": True,
            "returncode": res.returncode,
            "stdout_tail": "\n".join((res.stdout or "").splitlines()[-20:]),
            "stderr_tail": "\n".join((res.stderr or "").splitlines()[-10:]),
        }

    # Clean large temporary WAVs & raw frames unless --keep-artifacts
    cleaned: List[str] = []
    if not keep_artifacts:
        for rel in ("audio_raw.wav", "audio_1x_16k.wav", "audio_part_1x_16k.wav"):
            p = work_dir / rel
            if p.exists():
                try:
                    p.unlink()
                    cleaned.append(rel)
                except OSError:
                    pass
        rf = work_dir / "raw_frames"
        if rf.exists():
            try:
                shutil.rmtree(rf)
                cleaned.append("raw_frames/")
            except OSError:
                pass

    return {
        "ok": True,
        "output_md": str(final_md_path),
        "attached_dir": str(target_att_dir) if optimized_images else None,
        "optimized_images": optimized_images,
        "linter": linter_result,
        "cleaned_artifacts": cleaned,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export synthesized lecture note to My-Wiki/000. Inbox")
    parser.add_argument("--work-dir", required=True, help="work/<lecture_id> directory")
    parser.add_argument("--draft", default=None, help="Path to note_draft.md (default: <work-dir>/note_draft.md)")
    parser.add_argument("--output-name", default=None, help="Override output .md filename")
    parser.add_argument("--attached-folder", default=None, help="Override 910. Attached subfolder name")
    parser.add_argument("--slides-map", default=None, help="Optional JSON file mapping embedded_name -> src_path")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing markdown instead of _v2 suffix")
    parser.add_argument("--no-lint", action="store_true", help="Skip vault_linter.py execution")
    parser.add_argument("--keep-artifacts", action="store_true", help="Keep temporary WAVs and raw_frames/")
    return parser.parse_args()


def main() -> int:
    import json

    args = parse_args()
    cfg = load_config()
    scfg = cfg.get("slides", {})
    slides_map = read_json(Path(args.slides_map)) if args.slides_map else None

    result = export_lecture_note(
        work_dir=Path(args.work_dir),
        draft_md_path=Path(args.draft) if args.draft else None,
        output_filename=args.output_name,
        attached_folder=args.attached_folder,
        slides_map=slides_map,
        max_width=int(scfg.get("max_attached_width", 1600)),
        max_kb=int(scfg.get("max_attached_kb", 500)),
        overwrite=args.overwrite,
        run_linter=not args.no_lint,
        keep_artifacts=args.keep_artifacts,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
