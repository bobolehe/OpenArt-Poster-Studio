from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from urllib.parse import urlparse

from open_source_engine.storage import configure_environment, configured_image_root

from .config import Settings


FIELDS = (
    "host", "port", "image_storage_path", "default_download_quantity",
    "min_short_side_px", "near_duplicate_hamming", "minimum_free_disk_gb",
    "request_timeout_seconds", "retry_attempts", "amazon_browser_proxy",
)

SOURCE_SHARED_FIELDS = (
    "min_short_side_px", "minimum_free_disk_gb", "request_timeout_seconds", "retry_attempts",
)


def _atomic_json(path: Path, value: dict) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _resolved_storage(root: Path, value: str) -> Path | None:
    text = os.path.expandvars(os.path.expanduser(str(value or "").strip()))
    if not text:
        return None
    path = Path(text)
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def _check_storage(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    marker = path / f".poster-studio-write-test-{uuid.uuid4().hex}"
    marker.write_text("ok", encoding="ascii")
    marker.unlink()


def _validate(root: Path, current: dict, payload: dict) -> dict:
    value = {**current}
    for field in FIELDS:
        if field in payload:
            value[field] = payload[field]
    def supplied(name: str, default):
        raw = value.get(name)
        return default if raw in (None, "") else raw

    value["host"] = str(supplied("host", "127.0.0.1")).strip()
    value["port"] = int(supplied("port", 8765))
    value["image_storage_path"] = str(value.get("image_storage_path") or "").strip()
    value["default_download_quantity"] = int(supplied("default_download_quantity", 10))
    value["min_short_side_px"] = int(supplied("min_short_side_px", 1200))
    value["near_duplicate_hamming"] = int(supplied("near_duplicate_hamming", 5))
    value["minimum_free_disk_gb"] = float(supplied("minimum_free_disk_gb", 10))
    value["request_timeout_seconds"] = int(supplied("request_timeout_seconds", 120))
    value["retry_attempts"] = int(supplied("retry_attempts", 4))
    value["amazon_browser_proxy"] = str(value.get("amazon_browser_proxy") or "http://127.0.0.1:3456").strip()
    limits = {
        "port": (1, 65535), "default_download_quantity": (1, 1000),
        "min_short_side_px": (256, 10000), "near_duplicate_hamming": (0, 64),
        "minimum_free_disk_gb": (0, 10000), "request_timeout_seconds": (5, 3600),
        "retry_attempts": (0, 20),
    }
    for field, (low, high) in limits.items():
        if not low <= value[field] <= high:
            raise ValueError(f"{field} 应在 {low} 到 {high} 之间")
    parsed = urlparse(value["amazon_browser_proxy"])
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Amazon 浏览器连接地址应为完整的 http/https URL")
    target = _resolved_storage(root, value["image_storage_path"])
    if target is not None:
        _check_storage(target)
    return value


def _apply_in_memory(settings: Settings, value: dict) -> None:
    for field in FIELDS:
        if hasattr(settings, field):
            setattr(settings, field, value[field])


def save_settings(root: Path, settings: Settings, payload: dict) -> dict:
    config_path = root / "config.json"
    current = json.loads(config_path.read_text(encoding="utf-8"))
    old_storage = _resolved_storage(root, str(current.get("image_storage_path") or ""))
    value = _validate(root, current, payload)
    new_storage = _resolved_storage(root, value["image_storage_path"])
    history = [str(path) for path in current.get("image_storage_history") or []]
    if old_storage is not None and old_storage != new_storage and str(old_storage) not in history:
        history.append(str(old_storage))
    if new_storage is not None:
        history = [path for path in history if _resolved_storage(root, path) != new_storage]
    current["image_storage_history"] = history
    for field in FIELDS:
        current[field] = value[field]
    _atomic_json(config_path, current)

    # Keep shared collector limits aligned while preserving every source's
    # source-specific API, rights and throttling configuration.
    for source in settings.sources:
        path = source.root(root) / "config.json"
        if not path.is_file():
            continue
        source_value = json.loads(path.read_text(encoding="utf-8"))
        for field in SOURCE_SHARED_FIELDS:
            source_value[field] = value[field]
        _atomic_json(path, source_value)

    _apply_in_memory(settings, value)
    storage = configure_environment(root)
    os.environ["POSTER_HUB_BROWSER_PROXY"] = value["amazon_browser_proxy"]
    return describe_settings(root, settings, configured=storage)


def describe_settings(root: Path, settings: Settings, configured: Path | None = None) -> dict:
    storage = configured if configured is not None else configured_image_root(root)
    if storage is None:
        storage_mode = "source_local"
        display_path = ""
        disk_path = root
    else:
        storage_mode = "custom"
        display_path = str(storage)
        disk_path = storage
    usage = shutil.disk_usage(disk_path)
    raw = json.loads((root / "config.json").read_text(encoding="utf-8"))
    return {
        "host": settings.host,
        "port": settings.port,
        "image_storage_path": settings.image_storage_path,
        "resolved_image_storage_path": display_path,
        "storage_mode": storage_mode,
        "storage_exists": disk_path.is_dir(),
        "storage_free_gb": round(usage.free / (1024 ** 3), 2),
        "default_download_quantity": settings.default_download_quantity,
        "min_short_side_px": settings.min_short_side_px,
        "near_duplicate_hamming": settings.near_duplicate_hamming,
        "minimum_free_disk_gb": settings.minimum_free_disk_gb,
        "request_timeout_seconds": settings.request_timeout_seconds,
        "retry_attempts": settings.retry_attempts,
        "amazon_browser_proxy": settings.amazon_browser_proxy,
        "restart_required_fields": ["host", "port"],
        "storage_note": "自定义目录用于后续新下载图片；已有图片保留原路径并继续正常显示。",
        "previous_image_storage_paths": raw.get("image_storage_history") or [],
    }


def choose_directory(initial: str = "") -> dict:
    """Open the native Windows folder picker for this local desktop service."""
    if os.name != "nt":
        raise RuntimeError("当前桌面文件夹选择器仅在 Windows 启用")
    initial_path = str(Path(initial).resolve()) if str(initial or "").strip() else ""
    script = r"""
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = '选择海报图片存放目录'
$dialog.ShowNewFolderButton = $true
if ($env:POSTER_STUDIO_INITIAL_DIR -and (Test-Path -LiteralPath $env:POSTER_STUDIO_INITIAL_DIR)) {
  $dialog.SelectedPath = $env:POSTER_STUDIO_INITIAL_DIR
}
if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
  Write-Output $dialog.SelectedPath
}
"""
    environment = {**os.environ, "POSTER_STUDIO_INITIAL_DIR": initial_path}
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    result = subprocess.run(
        ["powershell", "-NoProfile", "-STA", "-Command", script],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=environment, creationflags=flags, timeout=600,
    )
    if result.returncode:
        raise RuntimeError((result.stderr or "文件夹选择器运行失败").strip())
    selected = result.stdout.strip()
    return {"selected": bool(selected), "path": selected}
