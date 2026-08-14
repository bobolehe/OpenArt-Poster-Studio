from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Settings:
    bucket_base: str = "https://smithsonian-open-access.s3.us-west-2.amazonaws.com"
    metadata_prefix: str = "metadata/edan/"
    user_agent: str = "SmithsonianPosterStudio/1.0 (CC0 collection research)"
    request_timeout_seconds: int = 180
    retry_attempts: int = 4
    metadata_delay_seconds: float = 0.05
    image_delay_seconds: float = 1.0
    min_short_side_px: int = 1200
    queue_batch_size: int = 20
    queue_max_attempts: int = 5
    manifest_refresh_hours: int = 24
    minimum_free_disk_gb: float = 10.0
    trial_metadata_limit: int = 600
    trial_max_source_files: int = 32
    allowed_flat_terms: list[str] = field(
        default_factory=lambda: [
            "painting", "miniature", "print", "graphic arts", "drawing", "watercolor",
            "photograph", "photography", "photoprint", "photographic negative", "negative",
            "poster", "illustration", "map", "chart", "atlas", "manuscript", "book",
            "album", "silhouette", "ephemera", "postcard", "blueprint", "design",
            "calligraphy", "scroll", "woodblock", "rubbing", "stencil", "folio",
        ]
    )
    allowed_medium_terms: list[str] = field(
        default_factory=lambda: [
            "oil on", "tempera", "watercolor", "gouache", "ink on", "graphite",
            "charcoal", "pastel", "etching", "engraving", "lithograph", "linocut",
            "woodcut", "woodblock", "screenprint", "silkscreen", "photograph",
            "albumen", "gelatin silver", "chromolithograph", "aquatint", "drypoint",
            "monotype", "cyanotype", "collotype", "mezzotint", "paper", "parchment",
        ]
    )
    rejected_terms: list[str] = field(
        default_factory=lambda: [
            "sculpture", "statue", "statuette", "vessel", "ceramic", "furniture",
            "jewelry", "jewellery", "ornament", "coin", "medal", "weapon", "armor",
            "costume", "basket", "installation", "video", "sound recording", "audio",
            "musical instrument", "architectural element", "relief", "tapestry", "textile",
            "glass", "porcelain", "bronze", "marble", "stone carving", "wood carving",
            "metalwork", "enamel", "lacquer", "ivory", "mask", "tool and equipment",
            "fossil", "mineral", "meteorite", "specimen", "taxidermy", "bone", "shell",
            "invertebrate", "insect specimen", "herbarium specimen", "motion picture",
            "videocassette", "audio cassette", "open reel audiotape", "gigabytes",
        ]
    )

    @classmethod
    def from_file(cls, path: Path) -> "Settings":
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        known = set(cls.__dataclass_fields__)
        return cls(**{key: value for key, value in data.items() if key in known})
