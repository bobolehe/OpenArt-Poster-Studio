from __future__ import annotations

import json
import os
from pathlib import Path


ENV_IMAGE_ROOT = "POSTER_STUDIO_IMAGE_ROOT"


def _expanded(path: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(path)))


def configured_image_root(project_root: Path) -> Path | None:
    """Return the configured external image root, or None for source-local storage."""
    value = str(os.environ.get(ENV_IMAGE_ROOT) or "").strip()
    if not value:
        config_path = project_root / "config.json"
        if config_path.is_file():
            value = str(json.loads(config_path.read_text(encoding="utf-8")).get("image_storage_path") or "").strip()
    if not value:
        return None
    path = _expanded(value)
    if not path.is_absolute():
        path = project_root / path
    return path.resolve()


def configured_image_roots(project_root: Path) -> list[Path]:
    roots: list[Path] = []
    current = configured_image_root(project_root)
    if current is not None:
        roots.append(current)
    config_path = project_root / "config.json"
    if config_path.is_file():
        raw = json.loads(config_path.read_text(encoding="utf-8"))
        for value in raw.get("image_storage_history") or []:
            path = _expanded(str(value))
            if not path.is_absolute():
                path = project_root / path
            resolved = path.resolve()
            if resolved not in roots:
                roots.append(resolved)
    return roots


def configure_environment(project_root: Path) -> Path | None:
    """Load the project setting into the process environment for child collectors."""
    previous = os.environ.pop(ENV_IMAGE_ROOT, None)
    try:
        root = configured_image_root(project_root)
    finally:
        if previous is not None:
            os.environ[ENV_IMAGE_ROOT] = previous
    if root is None:
        os.environ.pop(ENV_IMAGE_ROOT, None)
    else:
        os.environ[ENV_IMAGE_ROOT] = str(root)
    return root


def image_destination(source_root: Path, source_id: str, folder: str, filename: str) -> tuple[Path, str]:
    """Return the filesystem target and the value persisted in a source database."""
    project_root = source_root.resolve().parents[1]
    external = configured_image_root(project_root)
    if external is None:
        relative = Path("data") / "images" / folder / filename
        return source_root / relative, relative.as_posix()
    target = (external / source_id / folder / filename).resolve()
    return target, target.as_posix()


def resolve_stored_path(source_root: Path, stored_path: str | Path) -> Path:
    path = Path(str(stored_path))
    return path if path.is_absolute() else source_root / path


def storage_disk_path(source_root: Path) -> Path:
    external = configured_image_root(source_root.resolve().parents[1])
    return external if external is not None else source_root
