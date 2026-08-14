from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Settings:
    api_base: str = "https://openaccess-api.clevelandart.org/api"
    user_agent: str = "CMAPosterStudio/1.0 (CC0 collection research)"
    request_timeout_seconds: int = 120
    retry_attempts: int = 4
    metadata_page_size: int = 1000
    api_delay_seconds: float = 0.25
    image_delay_seconds: float = 1.0
    image_variant: str = "print"
    min_short_side_px: int = 1200
    queue_batch_size: int = 20
    queue_max_attempts: int = 5
    full_refresh_days: int = 7
    incremental_refresh_hours: int = 24
    minimum_free_disk_gb: float = 10.0
    allowed_artwork_types: list[str] = field(
        default_factory=lambda: [
            "painting", "print", "drawing", "watercolor", "photograph",
            "photography", "poster", "manuscript", "album", "book",
            "woodblock", "rubbing", "stencil", "portrait miniature",
        ]
    )
    allowed_technique_terms: list[str] = field(
        default_factory=lambda: [
            "oil on", "tempera", "watercolor", "gouache", "ink on",
            "graphite", "charcoal", "pastel", "etching", "engraving",
            "lithograph", "linocut", "woodcut", "woodblock", "screenprint",
            "silkscreen", "photograph", "albumen", "gelatin silver",
            "chromolithograph", "aquatint", "drypoint", "monotype",
        ]
    )
    rejected_terms: list[str] = field(
        default_factory=lambda: [
            "sculpture", "vessel", "ceramic", "furniture", "jewelry", "coin",
            "weapon", "armor", "costume", "basket", "installation", "video",
            "sound", "architectural element", "relief", "tapestry", "textile",
            "glass", "porcelain", "bronze", "marble", "stone", "wood carving",
            "metalwork", "enamel", "lacquer", "ivory", "mask", "statuette",
        ]
    )

    @classmethod
    def from_file(cls, path: Path) -> "Settings":
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        known = set(cls.__dataclass_fields__)
        return cls(**{key: value for key, value in data.items() if key in known})
