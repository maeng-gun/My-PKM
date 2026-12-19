"""Configuration loader and atomic checkpoint state manager."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

SKILL_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = SKILL_ROOT.parent.parent.parent
DEFAULT_CONFIG_PATH = SKILL_ROOT / "config.yaml"


def load_config(config_path: Optional[Path] = None) -> Dict[str, Any]:
    """Load config.yaml and return raw dictionary."""
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Invalid YAML config structure in {path}")
    return data


def resolve_path(path_value: str | Path, base_dir: Path = REPO_ROOT) -> Path:
    """Resolve relative paths against repository root."""
    p = Path(path_value)
    if p.is_absolute():
        return p
    return (base_dir / p).resolve()


def get_resolved_paths(cfg: Dict[str, Any], base_dir: Path = REPO_ROOT) -> Dict[str, Any]:
    """Return resolved vault and working directory paths."""
    vault = cfg.get("vault", {})
    paths = cfg.get("paths", {})
    return {
        "vault_root": resolve_path(vault.get("root", "./My-Wiki"), base_dir),
        "inbox_dir": resolve_path(vault.get("inbox_dir", "./My-Wiki/000. Inbox"), base_dir),
        "attached_dir": resolve_path(
            vault.get("attached_dir", "./My-Wiki/900. config/910. Attached"), base_dir
        ),
        "duplicate_scan_dirs": [
            resolve_path(d, base_dir)
            for d in vault.get(
                "duplicate_scan_dirs",
                ["./My-Wiki/000. Inbox", "./My-Wiki/300. Sources/310. 밸리 AI 리포트"],
            )
        ],
        "work_dir": resolve_path(
            paths.get("work_dir", "./.agents/skills/valley_lecture_noter/work"), base_dir
        ),
        "bin_dir": resolve_path(
            paths.get("bin_dir", "./.agents/skills/valley_lecture_noter/bin"), base_dir
        ),
    }


def write_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    """Atomically write UTF-8 JSON file using temp file + replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def read_json(path: Path, default: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Read UTF-8 JSON file or return default if missing."""
    if not path.exists():
        return {} if default is None else dict(default)
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


class StateManager:
    """Manages stage completion checkpoints in work/<lecture_id>/state.json."""

    def __init__(self, work_dir: Path) -> None:
        self.work_dir = Path(work_dir)
        self.state_path = self.work_dir / "state.json"
        self.data: Dict[str, Any] = read_json(
            self.state_path,
            default={
                "lecture_id": self.work_dir.name,
                "stages": {},
                "artifacts": {},
            },
        )

    def is_done(self, stage: str) -> bool:
        info = self.data.get("stages", {}).get(stage, {})
        return info.get("status") == "done"

    def mark_done(self, stage: str, **details: Any) -> None:
        import datetime

        stages = self.data.setdefault("stages", {})
        stages[stage] = {
            "status": "done",
            "completed_at": datetime.datetime.now().isoformat(timespec="seconds"),
            **details,
        }
        self.save()

    def mark_failed(self, stage: str, error: str) -> None:
        import datetime

        stages = self.data.setdefault("stages", {})
        stages[stage] = {
            "status": "failed",
            "failed_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "error": error,
        }
        self.save()

    def set_artifact(self, key: str, value: Any) -> None:
        self.data.setdefault("artifacts", {})[key] = value
        self.save()

    def get_artifact(self, key: str, default: Any = None) -> Any:
        return self.data.get("artifacts", {}).get(key, default)

    def save(self) -> None:
        write_json_atomic(self.state_path, self.data)
