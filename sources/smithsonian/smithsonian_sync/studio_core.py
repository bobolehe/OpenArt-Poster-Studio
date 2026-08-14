from __future__ import annotations

import colorsys
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageStat

from .amazon_research import BrowserProxyAmazonCollector, research_for_object
from .database import Database


SUBJECT_RULES = {
    # Keep broad scenery ahead of incidental details such as a tree or a bird.
    # The scorer below also gives exact Smithsonian subject tags substantially more
    # weight than words found only in the title/medium.
    "landscape": ["landscape", "mountain", "river", "lake", "forest", "valley", "waterfall", "yosemite"],
    "coastal": ["sea", "ocean", "coast", "beach", "shore", "marine"],
    "botanical": ["flower", "plant", "tree", "garden", "fruit", "botanical", "blossom"],
    "animal": ["animal", "horse", "dog", "cat", "lion", "frog", "deer"],
    "bird": ["bird", "birds", "eagle", "owl", "duck"],
    "insect": ["insect", "butterfly", "moth", "bee"],
    "portrait": ["portrait", "woman", "man", "girl", "boy", "family", "maiden"],
    "architecture": ["architecture", "building", "church", "bridge", "city", "street"],
    "religious": ["madonna", "virgin", "christ", "saint", "crucifixion", "nativity"],
    "celestial": ["astronomy", "moon", "sun", "star", "celestial"],
    "map": ["map", "chart", "atlas"],
    "abstract": ["abstract", "geometric", "pattern", "ornament", "wallpaper"],
}

STYLE_RULES = [
    ("post-impressionism", "Post-Impressionist Art"),
    ("impressionism", "Impressionist Art"),
    ("realism", "Realist Painting"),
    ("modernism", "Modernist Art"),
    ("art nouveau", "Art Nouveau"),
    ("art deco", "Art Deco"),
    ("renaissance", "Renaissance Art"),
    ("baroque", "Baroque Art"),
    ("classicism", "Classical Art"),
    ("romanticism", "Romantic Art"),
    ("surrealism", "Surrealist Art"),
    ("cubism", "Cubist Art"),
    ("expressionism", "Expressionist Art"),
    ("minimalism", "Minimalist Art"),
]


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _unique(values: list[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        value = value.strip()
        if value and value not in result:
            result.append(value)
    return result


def _colour_name(rgb: tuple[int, int, int]) -> str:
    r, g, b = (x / 255 for x in rgb)
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    if v < 0.18:
        return "black"
    if s < 0.12:
        return "white" if v > 0.86 else "gray" if v > 0.42 else "charcoal"
    degree = h * 360
    if 18 <= degree < 58 and s < 0.38:
        return "beige" if v > 0.58 else "brown"
    if 10 <= degree < 48 and v < 0.52:
        return "brown"
    if degree < 18 or degree >= 345:
        return "red"
    if degree < 45:
        return "orange"
    if degree < 68:
        return "gold"
    if degree < 165:
        return "green"
    if degree < 195:
        return "teal"
    if degree < 255:
        return "blue"
    if degree < 290:
        return "purple"
    if degree < 345:
        return "rose"
    return "neutral"


def _palette(image: Image.Image, count: int = 5) -> tuple[list[str], list[str]]:
    thumb = image.convert("RGB")
    thumb.thumbnail((320, 320))
    quantized = thumb.quantize(colors=count, method=Image.Quantize.MEDIANCUT)
    palette = quantized.getpalette() or []
    colors = sorted(quantized.getcolors() or [], reverse=True)
    rgb_values = []
    for _, index in colors[:count]:
        rgb_values.append(tuple(palette[index * 3 : index * 3 + 3]))
    hexes = ["#%02x%02x%02x" % tuple(x) for x in rgb_values]
    names = _unique([_colour_name(tuple(x)) for x in rgb_values])
    return hexes, names


def _metadata_tags(record: sqlite3.Row) -> tuple[list[str], dict]:
    raw = json.loads(record["raw_json"] or "{}")
    content = raw.get("content") or {}
    indexed = content.get("indexedStructured") or {}
    freetext = content.get("freetext") or {}

    def indexed_values(name: str) -> list[str]:
        value = indexed.get(name) or []
        if isinstance(value, str):
            value = [value]
        return [str(x).strip() for x in value if str(x).strip()]

    def free_values(name: str) -> list[str]:
        return [
            str(x.get("content") or "").strip()
            for x in (freetext.get(name) or [])
            if isinstance(x, dict) and str(x.get("content") or "").strip()
        ]

    cultures = indexed_values("culture")
    topics = indexed_values("topic")
    object_types = indexed_values("object_type") or free_values("objectType")
    places = indexed_values("place")
    descriptive = [
        record["classification"] or "",
        record["object_name"] or "",
        record["medium"] or "",
        *topics,
        *object_types,
        *cultures,
        *places,
    ]
    api_tags = _unique([str(x) for x in descriptive])
    notes = free_values("notes") + free_values("physicalDescription")
    fields = {
        "title": record["title"] or "",
        "artist": record["artist"] or "",
        "object_date": record["object_date"] or "",
        "classification": record["classification"] or "",
        "object_name": record["object_name"] or "",
        "medium": record["medium"] or "",
        "department": record["department"] or "",
        "api_tags": api_tags,
        "style_titles": _unique([record["department"] or "", *topics, *object_types, *cultures, *notes]),
        "culture": "; ".join(cultures),
        "description": "; ".join(notes[:12]),
        "accession_number": str(((content.get("descriptiveNonRepeating") or {}).get("record_ID") or "")),
    }
    return api_tags, fields


def _contains_term(text: str, term: str) -> bool:
    return bool(re.search(rf"(?<![a-z]){re.escape(term)}s?(?![a-z])", text))


def _rank_subjects(title: str, api_tags: list[str], other_text: str) -> list[str]:
    normalized_tags = [re.sub(r"\s+", " ", x.lower()).strip() for x in api_tags]
    scores: list[tuple[int, int, str]] = []
    for order, (name, terms) in enumerate(SUBJECT_RULES.items()):
        score = 0
        for tag in normalized_tags:
            if tag.rstrip("s") == name.rstrip("s"):
                score += 12
            for term in terms:
                if tag.rstrip("s") == term.rstrip("s"):
                    score += 5
                elif _contains_term(tag, term):
                    score += 1
        score += 3 * sum(_contains_term(title.lower(), term) for term in terms)
        score += sum(_contains_term(other_text.lower(), term) for term in terms)
        if score:
            scores.append((score, -order, name))
    scores.sort(reverse=True)
    return [name for _, _, name in scores] or ["fine art"]


def _derive_styles(source_fields: dict, medium: str, classification: str) -> list[str]:
    tagged = [str(x).lower() for x in (source_fields.get("style_titles") or [])]
    styles = []
    for term, label in STYLE_RULES:
        matches = [tag for tag in tagged if _contains_term(tag, term)]
        if term == "impressionism":
            matches = [tag for tag in matches if "post-impressionism" not in tag]
        if matches:
            styles.append(label)
    if styles:
        return _unique(styles)
    if "photo" in medium or "photo" in classification:
        return ["Vintage Photography"]
    if any(x in medium for x in ["etch", "lithograph", "engraving", "woodcut"]):
        return ["Vintage Print"]
    if "watercolor" in medium:
        return ["Watercolor Art"]
    if "oil" in medium or "painting" in classification:
        return ["Classic Painting"]
    return ["Vintage Art"]


def analyse_object(root: Path, object_id: str, user_tags: list[str] | None = None) -> dict:
    db = Database(root / "data" / "smithsonian_open_access.sqlite3")
    try:
        record = db.object(object_id)
        if record is None or not record["image_path"]:
            raise ValueError(f"object {object_id} has no downloaded image")
        path = root / record["image_path"]
        if not path.exists():
            raise FileNotFoundError(path)
        api_tags, source_fields = _metadata_tags(record)
        other_text = " ".join(
            [
                record["classification"] or "",
                record["object_name"] or "",
                record["medium"] or "",
                source_fields.get("description") or "",
            ]
        )
        subjects = _rank_subjects(record["title"] or "", api_tags, other_text)

        medium = str(record["medium"] or "").lower()
        classification = str(record["classification"] or "").lower()
        styles = _derive_styles(source_fields, medium, classification)
        culture = str(source_fields.get("culture") or "").lower()
        if "japan" in culture:
            styles.insert(0, "Japanese")

        with Image.open(path) as image:
            width, height = image.size
            hexes, color_names = _palette(image)
            gray = image.convert("L")
            gray.thumbnail((512, 512))
            stat = ImageStat.Stat(gray)
            brightness = round(stat.mean[0] / 255, 4)
            contrast = round(stat.stddev[0] / 128, 4)
        ratio = width / max(1, height)
        orientation = "landscape" if ratio > 1.1 else "portrait" if ratio < 0.9 else "square"
        mood = ["dark and dramatic" if brightness < 0.34 else "light and airy" if brightness > 0.72 else "muted vintage"]
        if "landscape" in subjects or "botanical" in subjects:
            rooms = ["living room", "bedroom", "office"]
        elif "portrait" in subjects or "religious" in subjects:
            rooms = ["living room", "study"]
        else:
            rooms = ["office", "gallery wall"]
        tags = _unique([str(x).strip().lower() for x in (user_tags or [])])
        data = {
            "object_id": object_id,
            "orientation": orientation,
            "aspect_ratio": round(ratio, 4),
            "dominant_colors": hexes,
            "color_names": color_names,
            "brightness": brightness,
            "contrast": contrast,
            "subject_tags": _unique(subjects),
            "style_tags": _unique(styles),
            "mood_tags": mood,
            "room_tags": rooms,
            "user_tags": tags,
            "source_fields": source_fields,
            "analyzed_at": now(),
        }
        db.conn.execute(
            """INSERT INTO visual_analysis(
                 object_id,orientation,aspect_ratio,dominant_colors_json,color_names_json,
                 brightness,contrast,subject_tags_json,style_tags_json,mood_tags_json,
                 room_tags_json,user_tags_json,source_fields_json,analyzed_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(object_id) DO UPDATE SET
                 orientation=excluded.orientation,aspect_ratio=excluded.aspect_ratio,
                 dominant_colors_json=excluded.dominant_colors_json,color_names_json=excluded.color_names_json,
                 brightness=excluded.brightness,contrast=excluded.contrast,
                 subject_tags_json=excluded.subject_tags_json,style_tags_json=excluded.style_tags_json,
                 mood_tags_json=excluded.mood_tags_json,room_tags_json=excluded.room_tags_json,
                 user_tags_json=excluded.user_tags_json,source_fields_json=excluded.source_fields_json,
                 analyzed_at=excluded.analyzed_at""",
            (
                object_id,
                orientation,
                data["aspect_ratio"],
                json.dumps(hexes),
                json.dumps(color_names),
                brightness,
                contrast,
                json.dumps(data["subject_tags"]),
                json.dumps(data["style_tags"]),
                json.dumps(mood),
                json.dumps(rooms),
                json.dumps(tags),
                json.dumps(source_fields, ensure_ascii=False),
                data["analyzed_at"],
            ),
        )
        db.conn.commit()
        return data
    finally:
        db.close()


def _title_case(value: str) -> str:
    return " ".join(x.capitalize() for x in value.split())


def _market_title(analysis: dict, research: dict) -> str:
    user_tags = analysis["user_tags"] or []
    subjects = user_tags or analysis["subject_tags"] or ["fine art"]
    subject = " ".join(_title_case(x) for x in subjects[:2]) if user_tags else _title_case(subjects[0])
    style = _title_case(analysis["style_tags"][0] if analysis["style_tags"] else "vintage art")
    market_counts = {
        str(x.get("term") or ""): int(x.get("count") or 0)
        for x in research.get("phrases") or []
    }
    market_terms = list(market_counts)

    # Recombine generic terms found across multiple Amazon result titles. Do not
    # reproduce a competitor title and do not use source artwork/artist/colour/orientation.
    if market_counts.get("wall art print", 0) >= 2 or market_counts.get("art print", 0) >= 2:
        product = "Wall Art Print"
    elif market_counts.get("poster print", 0) >= 2:
        product = "Poster Print"
    else:
        product = "Wall Art Poster"
    decor_candidates = [
        "vintage wall art",
        "classic wall art",
        "nature wall art",
        "botanical wall art",
        "landscape wall art",
        "animal wall art",
        "rustic wall decor",
        "farmhouse wall decor",
        "french country wall decor",
        "cottagecore wall decor",
        "gallery wall art",
        "aesthetic wall decor",
        "antique wall decor",
        "moody wall decor",
    ]
    selected = []
    lead_words = set(f"{style} {subject}".lower().split())
    for term in decor_candidates:
        if market_counts.get(term, 0) < 2:
            continue
        informative = set(term.split()) - {"wall", "art", "decor"}
        if informative and informative <= lead_words:
            continue
        selected.append(_title_case(term))
        if len(selected) == 2:
            break
    if not selected and market_counts.get("wall decor", 0) >= 2:
        selected = ["Wall Decor"]
    elif not selected:
        selected = ["Vintage Inspired Decor"]

    detected_rooms = []
    for room in ["living room", "bedroom", "office", "bathroom", "kitchen"]:
        if market_counts.get(f"{room} decor", 0) >= 2:
            detected_rooms.append(_title_case(room))
    rooms = " ".join(detected_rooms[:3])
    if rooms and selected == ["Wall Decor"]:
        selected = []
    parts = [f"{style} {subject} {product}", *selected]
    if rooms:
        parts.append(f"{rooms} Decor")
    parts.append("Unframed")
    return re.sub(r"\s+", " ", ", ".join(parts))[:195].rstrip(" ,")


def generate_title(
    root: Path,
    object_id: str,
    user_tags: list[str] | None = None,
    force_amazon: bool = False,
    collector: BrowserProxyAmazonCollector | None = None,
) -> dict:
    analysis = analyse_object(root, object_id, user_tags=user_tags)
    research = research_for_object(root, object_id, analysis, force=force_amazon, collector=collector)
    db = Database(root / "data" / "smithsonian_open_access.sqlite3")
    try:
        title = _market_title(analysis, research)
        market_keywords = [x["term"] for x in research.get("phrases") or []]
        keywords = _unique(
            [
                *analysis["user_tags"],
                *analysis["subject_tags"],
                *analysis["style_tags"],
                *analysis["mood_tags"],
                *market_keywords,
                "public domain art print",
            ]
        )
        timestamp = now()
        db.conn.execute(
            """INSERT INTO title_drafts(object_id,title,keywords_json,status,generated_at,updated_at)
               VALUES(?,?,?,'draft',?,?)
               ON CONFLICT(object_id) DO UPDATE SET title=excluded.title,
                 keywords_json=excluded.keywords_json,status='draft',updated_at=excluded.updated_at""",
            (object_id, title, json.dumps(keywords), timestamp, timestamp),
        )
        db.conn.commit()
        return {
            "object_id": object_id,
            "title": title,
            "keywords": keywords,
            "analysis": analysis,
            "amazon_research": research,
        }
    finally:
        db.close()


def analysis_from_row(row: sqlite3.Row | None) -> dict | None:
    if row is None or row["analysis_object_id"] is None:
        return None
    return {
        "orientation": row["orientation"],
        "dominant_colors": json.loads(row["dominant_colors_json"] or "[]"),
        "color_names": json.loads(row["color_names_json"] or "[]"),
        "subject_tags": json.loads(row["subject_tags_json"] or "[]"),
        "style_tags": json.loads(row["style_tags_json"] or "[]"),
        "mood_tags": json.loads(row["mood_tags_json"] or "[]"),
        "room_tags": json.loads(row["room_tags_json"] or "[]"),
        "user_tags": json.loads(row["user_tags_json"] or "[]"),
    }
