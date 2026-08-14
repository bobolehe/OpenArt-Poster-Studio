from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SourceConfig:
    source_id: str
    label: str
    engine_path: str
    database: str
    color: str
    enabled: bool = True

    def root(self, project_root: Path) -> Path:
        return (project_root / self.engine_path).resolve()

    def db_path(self, project_root: Path) -> Path:
        return self.root(project_root) / self.database


@dataclass
class Settings:
    host: str
    port: int
    min_short_side_px: int
    near_duplicate_hamming: int
    sources: list[SourceConfig]
    image_storage_path: str = ""
    default_download_quantity: int = 10
    minimum_free_disk_gb: float = 10.0
    request_timeout_seconds: int = 120
    retry_attempts: int = 4
    amazon_browser_proxy: str = "http://127.0.0.1:3456"

    @classmethod
    def from_file(cls, path: Path) -> "Settings":
        raw = json.loads(path.read_text(encoding="utf-8"))
        sources = [SourceConfig(**item) for item in raw.get("sources") or []]
        return cls(
            host=str(raw.get("host") or "127.0.0.1"),
            port=int(raw.get("port") or 8765),
            min_short_side_px=int(raw.get("min_short_side_px") or 1200),
            near_duplicate_hamming=int(raw.get("near_duplicate_hamming") or 5),
            sources=sources,
            image_storage_path=str(raw.get("image_storage_path") or ""),
            default_download_quantity=int(raw.get("default_download_quantity") or 10),
            minimum_free_disk_gb=float(raw.get("minimum_free_disk_gb") if raw.get("minimum_free_disk_gb") is not None else 10.0),
            request_timeout_seconds=int(raw.get("request_timeout_seconds") or 120),
            retry_attempts=int(raw.get("retry_attempts") if raw.get("retry_attempts") is not None else 4),
            amazon_browser_proxy=str(raw.get("amazon_browser_proxy") or "http://127.0.0.1:3456"),
        )

    def source(self, source_id: str) -> SourceConfig:
        for source in self.sources:
            if source.source_id == source_id:
                return source
        raise KeyError(source_id)
