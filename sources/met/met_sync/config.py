from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Settings:
    api_base: str = "https://collectionapi.metmuseum.org/public/collection/v1"
    user_agent: str = "MetOpenAccessSync/1.0 (catalog research)"
    requests_per_second: float = 10.0
    metadata_workers: int = 10
    image_workers: int = 3
    request_timeout_seconds: int = 60
    retry_attempts: int = 4
    incremental_overlap_days: int = 2
    min_short_side_px: int = 2400
    queue_batch_size: int = 200
    queue_max_attempts: int = 5
    full_id_reconcile_days: int = 30
    minimum_free_disk_gb: float = 10.0
    auto_priority_department_ids: list[int] = field(default_factory=lambda: [11, 9, 19])
    allowed_classifications: list[str] = field(
        default_factory=lambda: [
            "paintings",
            "prints",
            "drawings",
            "photographs",
            "maps",
            "textiles",
            "works on paper",
        ]
    )
    allowed_object_names: list[str] = field(
        default_factory=lambda: [
            "painting",
            "print",
            "drawing",
            "photograph",
            "map",
            "poster",
            "watercolor",
            "wallpaper",
        ]
    )
    rejected_terms: list[str] = field(
        default_factory=lambda: [
            "sculpture",
            "ceramic",
            "furniture",
            "jewelry",
            "vase",
            "bowl",
            "plate",
            "fragment",
            "statuette",
            "costume",
            "weapon",
            "armor",
            "coin",
        ]
    )
    bootstrap_queries: list[str] = field(
        default_factory=lambda: [
            "landscape painting",
            "botanical print",
            "flowers painting",
            "mountain landscape",
            "birds print",
            "astronomy print",
            "map",
        ]
    )

    @classmethod
    def from_file(cls, path: Path) -> "Settings":
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})
