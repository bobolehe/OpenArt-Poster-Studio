from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    site_base: str
    dbpedia_lookup: str
    user_agent: str
    request_timeout_seconds: int
    retry_attempts: int
    site_requests_per_second: float
    enrichment_requests_per_second: float
    workers: int
    cache_hours: int
    canada_public_domain_death_cutoff: int
    minimum_match_confidence: float
    open_asset_match_threshold: float
    min_short_side_px: int
    minimum_free_disk_gb: float

    @classmethod
    def from_file(cls, path: Path) -> "Settings":
        return cls(**json.loads(path.read_text(encoding="utf-8")))
