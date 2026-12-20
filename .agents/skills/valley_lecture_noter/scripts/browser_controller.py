"""Python bridge to ego-browser v2.3.1 workers and vault duplicate URL checks."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
WORKERS_DIR = SCRIPT_DIR / "ego_workers"

SPECIAL_LECTURE_ID_RE = re.compile(r"/neuron-club/special-lectures/([^/?#\s\)\"']+)", re.IGNORECASE)
TRAINING_LECTURE_ID_RE = re.compile(r"/training/([^/?#\s\)\"']+)/lecture/([^/?#\s\)\"']+)", re.IGNORECASE)
URL_ID_RE = SPECIAL_LECTURE_ID_RE
SOURCE_URL_LINE_RE = re.compile(
    r"(?:^source_url\s*:\s*[\"']?([^\"'\r\n]+)|원문\s*링크\**\s*:\s*\[?[^\]]*\]?\(?([^)\s]+))",
    re.MULTILINE,
)


def detect_lecture_type(url: str) -> str:
    """Return 'training' for /training/ URLs, otherwise 'special_lecture'."""
    if "/training/" in (url or "").lower():
        return "training"
    return "special_lecture"


def extract_program_slug(url: str) -> Optional[str]:
    """Extract program slug from a Valley AI training lecture URL."""
    m = TRAINING_LECTURE_ID_RE.search(url or "")
    return m.group(1) if m else None


def extract_lecture_id(url: str) -> Optional[str]:
    """Extract Valley AI lecture ID from a special-lectures or training detail URL."""
    mt = TRAINING_LECTURE_ID_RE.search(url or "")
    if mt:
        return mt.group(2)
    ms = SPECIAL_LECTURE_ID_RE.search(url or "")
    return ms.group(1) if ms else None


def normalize_url(url: str) -> str:
    """Normalize URL for duplicate comparison."""
    return (url or "").strip().split("?")[0].split("#")[0].rstrip("/").lower()


def find_duplicate_lecture(source_url: str, scan_dirs: List[Path]) -> Optional[Tuple[Path, str]]:
    """Scan Obsidian markdown files for matching YAML source_url or body 원문링크."""
    norm_target = normalize_url(source_url)
    target_id = extract_lecture_id(source_url)
    if not norm_target:
        return None

    for scan_dir in scan_dirs:
        scan_dir = Path(scan_dir)
        if not scan_dir.exists():
            continue
        for md_path in scan_dir.rglob("*.md"):
            try:
                text = md_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for m in SOURCE_URL_LINE_RE.finditer(text):
                found = (m.group(1) or m.group(2) or "").strip()
                if not found:
                    continue
                if normalize_url(found) == norm_target:
                    return (md_path, found)
                if target_id and extract_lecture_id(found) == target_id:
                    return (md_path, found)
            # Also catch bare URL occurrences in markdown body
            if target_id and (f"/special-lectures/{target_id}" in text or f"/lecture/{target_id}" in text):
                return (md_path, f"id:{target_id}")
    return None


def _build_ego_command(worker_path: Path, job_file: Path) -> List[str]:
    """Build ego-browser nodejs command injecting globalThis.__VLN_JOB_FILE."""
    worker_uri = worker_path.resolve().as_posix()
    job_uri = job_file.resolve().as_posix()
    # No double quotes inside -e for PowerShell/cmd safety; single-quoted JS strings.
    expr = f"globalThis.__VLN_JOB_FILE='{job_uri}';await import('file:///{worker_uri}')"
    return ["ego-browser", "nodejs", "-e", expr]


def _run_worker_sync(worker_name: str, job_payload: Dict[str, Any], timeout: int = 120) -> Tuple[int, Dict[str, Any], str]:
    """Write job JSON, invoke ego-browser worker synchronously, and read output JSON."""
    worker_path = WORKERS_DIR / worker_name
    if not worker_path.exists():
        raise FileNotFoundError(f"ego worker not found: {worker_path}")

    tmp_dir = Path(tempfile.gettempdir()) / "vln_jobs"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex[:10]
    job_file = tmp_dir / f"job_{token}.json"
    out_file = tmp_dir / f"out_{token}.json"

    payload = dict(job_payload)
    payload["outFile"] = out_file.as_posix()
    job_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    try:
        cmd = _build_ego_command(worker_path, job_file)
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        out_data: Dict[str, Any] = {}
        if out_file.exists():
            try:
                out_data = json.loads(out_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                out_data = {"ok": False, "error": "INVALID_OUT_JSON"}
        combined_log = (res.stdout or "") + ("\n" + res.stderr if res.stderr else "")
        return res.returncode, out_data, combined_log.strip()
    finally:
        for p in (job_file, out_file):
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass


def probe_open_lecture_tab(
    lecture_url_pattern: str = "valley.town/neuron-club/special-lectures/",
    training_url_pattern: str = "valley.town/training/",
) -> Dict[str, Any]:
    """Probe open user ego-browser tabs for Valley AI special-lectures or training URL."""
    rc, out_data, log = _run_worker_sync(
        "probe_user_tab.mjs",
        {
            "lectureUrlPattern": lecture_url_pattern,
            "trainingUrlPattern": training_url_pattern,
        },
        timeout=45,
    )
    if not out_data:
        return {"ok": False, "rc": rc, "selected": None, "log": log}
    out_data["rc"] = rc
    return out_data


def inspect_lecture(
    url: Optional[str],
    task_space_name: str = "valley-lecture-noter",
    list_url: str = "https://www.valley.town/neuron-club/special-lectures",
    pick_latest: bool = False,
) -> Dict[str, Any]:
    """Open isolated TaskSpace and extract lecture metadata."""
    rc, out_data, log = _run_worker_sync(
        "inspect_lecture.mjs",
        {
            "taskSpaceName": task_space_name,
            "url": url,
            "listUrl": list_url,
            "pickLatest": pick_latest,
        },
        timeout=90,
    )
    if not out_data:
        raise RuntimeError(f"inspect_lecture failed (rc={rc}): {log}")
    out_data["rc"] = rc
    if rc == 2 or out_data.get("error") == "AUTH_REQUIRED":
        raise PermissionError(
            "Valley AI login session expired in ego-browser. Please sign in and retry."
        )
    if rc == 4 or out_data.get("error") == "LIST_PAGE_ONLY":
        return out_data
    if rc != 0 or not out_data.get("ok"):
        raise RuntimeError(f"inspect_lecture error (rc={rc}): {out_data} | {log}")
    return out_data


def finish_task_space(task_space_name: str = "valley-lecture-noter") -> Dict[str, Any]:
    """Close isolated TaskSpace cleanly."""
    rc, out_data, log = _run_worker_sync(
        "finish_space.mjs",
        {"taskSpaceName": task_space_name},
        timeout=30,
    )
    return {"ok": rc == 0, "rc": rc, "data": out_data, "log": log}


def start_user_space_playback(
    url: str,
    playback_rate: float = 1.25,
    start_at_sec: float = 0.0,
    reuse_user_tab: bool = True,
) -> Dict[str, Any]:
    """Play lecture in Space 0 and hand control back so audio is UNMUTED."""
    rc, out_data, log = _run_worker_sync(
        "start_user_space_playback.mjs",
        {
            "url": url,
            "playbackRate": playback_rate,
            "startAtSec": start_at_sec,
            "reuseUserTab": bool(reuse_user_tab),
        },
        timeout=90,
    )
    if not out_data:
        raise RuntimeError(f"start_user_space_playback failed (rc={rc}): {log}")
    if rc == 2 or out_data.get("error") == "AUTH_REQUIRED":
        raise PermissionError(
            "Valley AI login session expired in ego-browser. Please sign in and retry."
        )
    if rc != 0 or not out_data.get("ok"):
        raise RuntimeError(f"start_user_space_playback error (rc={rc}): {out_data} | {log}")
    return out_data


def stop_user_space_playback(
    space_id: int,
    temp_tab_label: Optional[str],
    restore_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Re-claim Space 0 briefly, pause lecture, restore user tab URL if reused, or close temp tab."""
    rc, out_data, log = _run_worker_sync(
        "stop_user_space_playback.mjs",
        {"spaceId": space_id, "tempTabLabel": temp_tab_label, "restoreUrl": restore_url},
        timeout=45,
    )
    return {"ok": rc == 0, "rc": rc, "data": out_data, "log": log}


def run_play_and_capture(
    url: str,
    raw_frames_dir: Path,
    manifest_path: Path,
    playback_rate: float = 1.25,
    capture_interval_sec: int = 10,
    buffering_timeout_sec: int = 90,
    test_seconds: int = 0,
    start_at_sec: float = 0.0,
    duration_fallback_sec: int = 0,
    task_space_name: str = "valley-lecture-noter",
    capture_screenshots: bool = False,
    on_playback_started: Optional[Callable[[Dict[str, Any]], None]] = None,
    on_capture_done: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Run play_and_capture.mjs and synchronize callbacks on stdout JSON events."""
    worker_path = WORKERS_DIR / "play_and_capture.mjs"
    if not worker_path.exists():
        raise FileNotFoundError(f"ego worker not found: {worker_path}")

    tmp_dir = Path(tempfile.gettempdir()) / "vln_jobs"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex[:10]
    job_file = tmp_dir / f"cap_{token}.json"

    payload = {
        "taskSpaceName": task_space_name,
        "url": url,
        "playbackRate": playback_rate,
        "captureIntervalSec": capture_interval_sec,
        "bufferingTimeoutSec": buffering_timeout_sec,
        "testSeconds": test_seconds,
        "startAtSec": start_at_sec,
        "durationFallbackSec": duration_fallback_sec,
        "captureScreenshots": bool(capture_screenshots),
        "rawFramesDir": Path(raw_frames_dir).resolve().as_posix(),
        "manifestPath": Path(manifest_path).resolve().as_posix(),
    }
    job_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    cmd = _build_ego_command(worker_path, job_file)
    playback_started_evt: Optional[Dict[str, Any]] = None
    capture_done_evt: Optional[Dict[str, Any]] = None
    error_evt: Optional[Dict[str, Any]] = None
    raw_lines: List[str] = []

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            raw_lines.append(line)
            if line.startswith("{") and line.endswith("}"):
                try:
                    evt = json.loads(line)
                except json.JSONDecodeError:
                    print(f"[ego] {line}")
                    continue
                et = evt.get("event")
                if et == "PLAYBACK_STARTED":
                    playback_started_evt = evt
                    if on_playback_started:
                        on_playback_started(evt)
                elif et == "CAPTURE_DONE":
                    capture_done_evt = evt
                    if on_capture_done:
                        on_capture_done(evt)
                elif et == "ERROR":
                    error_evt = evt
                    print(f"[ego:ERROR] {line}")
                elif et == "FRAME_CAPTURE_WARN":
                    print(f"[ego:WARN] {line}")
            else:
                print(f"[ego] {line}")

        rc = proc.wait(timeout=60)
        if error_evt or rc != 0 or capture_done_evt is None:
            raise RuntimeError(
                f"play_and_capture failed (rc={rc}): error={error_evt}, tail={raw_lines[-8:]}"
            )
        return {
            "ok": True,
            "playback_started": playback_started_evt,
            "capture_done": capture_done_evt,
        }
    finally:
        try:
            if job_file.exists():
                job_file.unlink()
        except OSError:
            pass
