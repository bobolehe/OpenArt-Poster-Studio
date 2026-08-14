from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Settings:
    api_base: str = "https://api.artic.edu/api/v1"
    data_dump_url: str = "https://artic-api-data.s3.amazonaws.com/artic-api-data.tar.bz2"
    user_agent: str = "AICPosterStudio/1.0 (open-access catalog research)"
    request_timeout_seconds: int = 90
    retry_attempts: int = 4
    image_delay_seconds: float = 1.0
    api_scrape_delay_seconds: float = 1.0
    iiif_width_px: int = 1686
    min_short_side_px: int = 900
    queue_batch_size: int = 20
    queue_max_attempts: int = 5
    dump_check_hours: int = 24
    live_refresh_hours: int = 24
    minimum_free_disk_gb: float = 10.0
    allowed_artwork_types: list[str] = field(
        default_factory=lambda: [
            "painting", "print", "drawing and watercolor", "photograph",
            "poster", "textile", "book", "manuscript", "graphic design",
        ]
    )
    allowed_classification_terms: list[str] = field(
        default_factory=lambda: [
            "painting", "print", "drawing", "watercolor", "photograph",
            "poster", "works on paper", "woodblock", "etching", "lithograph",
        ]
    )
    rejected_terms: list[str] = field(
        default_factory=lambda: [
            "sculpture", "vessel", "ceramic", "furniture", "jewelry", "coin",
            "weapon", "armor", "costume", "basket", "installation", "video",
            "sound", "fragment", "architectural element",
        ]
    )

    @classmethod
    def from_file(cls, path: Path) -> "Settings":
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        known = set(cls.__dataclass_fields__)
        return cls(**{key: value for key, value in data.items() if key in known})
