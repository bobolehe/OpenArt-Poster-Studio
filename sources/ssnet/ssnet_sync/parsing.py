from __future__ import annotations

import html
import re
import urllib.parse
from difflib import SequenceMatcher

from bs4 import BeautifulSoup


def clean(value: object) -> str:
    return " ".join(str(value or "").replace("\xa0", " ").split()).strip()


def split_artist(value: str) -> tuple[str, str]:
    value = clean(value)
    match = re.search(r"[A-Za-zÀ-ÖØ-öø-ÿ]", value)
    if not match:
        return value, ""
    return value[: match.start()].strip(" -．·"), value[match.start() :].strip()


def parse_home_authors(text: str, base: str) -> list[dict]:
    soup = BeautifulSoup(text, "html.parser")
    results = []
    seen = set()
    for link in soup.select('a[href*="list1.asp?num="]'):
        href = urllib.parse.urljoin(base + "/", link.get("href") or "")
        artist_id = urllib.parse.parse_qs(urllib.parse.urlparse(href).query).get("num", [""])[0]
        if not artist_id or artist_id in seen:
            continue
        seen.add(artist_id)
        collapse = link.find_parent("div", class_=lambda x: x and "collapse" in x)
        movement = next(iter(collapse.stripped_strings), "") if collapse else ""
        # Most artist links first occur in the desktop accordion. A few only
        # occur in the mobile/card directory; there the movement is the nearest
        # heading immediately before the card group.
        if not movement:
            card_row = link.find_parent("div", class_=lambda x: x and "form-row" in x)
            heading = card_row.parent.find_previous_sibling(["h2", "h3", "h4", "h5", "h6"]) if card_row else None
            movement = heading.get_text(" ", strip=True) if heading else ""
        results.append(
            {
                "artist_id": artist_id,
                "name_zh": clean(link.get("title") or link.get_text(" ", strip=True)),
                "movement": clean(movement),
                "artist_url": f"{base}/list1.asp?num={artist_id}",
            }
        )
    return results


FIELD_MAP = {
    "編號": "object_id", "畫名": "title", "作者": "artist", "年份": "date",
    "材質": "medium", "原作材質": "medium", "尺寸": "dimensions",
    "原作尺寸": "dimensions", "館藏處": "collection",
}


def _field(text: str) -> tuple[str, str] | None:
    text = clean(text).replace("編 號", "編號").replace("畫 名", "畫名").replace("作 者", "作者")
    text = text.replace("年 份", "年份").replace("材 質", "材質").replace("尺 寸", "尺寸").replace("館 藏 處", "館藏處")
    parts = re.split(r"[：:]", text, maxsplit=1)
    if len(parts) != 2:
        return None
    key = FIELD_MAP.get(clean(parts[0]))
    return (key, clean(parts[1])) if key else None


def parse_legacy_artist_page(text: str, base: str) -> dict:
    soup = BeautifulSoup(text, "html.parser")
    records = []
    seen = set()
    for row in soup.find_all("tr"):
        fields = {}
        object_ids = []
        for item in row.find_all("li"):
            parsed = _field(item.get_text(" ", strip=True))
            if parsed:
                fields[parsed[0]] = parsed[1]
                if parsed[0] == "object_id":
                    object_ids.append(parsed[1])
        # The legacy layout nests each artwork row inside a larger table row.
        # Ignoring aggregate rows avoids pairing the last record's metadata
        # with the first record's image.
        if len(object_ids) != 1:
            continue
        object_id = fields.get("object_id")
        if not object_id or object_id in seen:
            continue
        seen.add(object_id)
        image = row.find("img", src=True)
        detail = row.find("a", href=re.compile(r"page(?:1)?\.asp\?id=", re.I))
        fields["preview_image_url"] = urllib.parse.urljoin(base + "/", image["src"]) if image else f"{base}/file/{object_id}/file1.jpg"
        fields["detail_url"] = urllib.parse.urljoin(base + "/", detail["href"]) if detail else f"{base}/page1.asp?id={urllib.parse.quote(object_id)}"
        records.append(fields)
    page_text = clean(soup.get_text(" ", strip=True))
    match = re.search(r"共\s*(\d+)\s*頁\s*[（(]\s*(\d+)\s*筆", page_text)
    return {
        "records": records,
        "page_count": int(match.group(1)) if match else 1,
        "work_count": int(match.group(2)) if match else len(records),
    }


def _plain_label(value) -> str:
    if isinstance(value, list):
        value = value[0] if value else ""
    return clean(re.sub(r"<[^>]+>", "", html.unescape(str(value or ""))))


def normalized_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def choose_dbpedia(query: str, payload: dict) -> dict | None:
    q = normalized_name(query)
    candidates = []
    for doc in payload.get("docs") or []:
        labels = [_plain_label(doc.get("label"))]
        labels += [_plain_label(x) for x in doc.get("redirectlabel") or []]
        similarity = max((SequenceMatcher(None, q, normalized_name(x)).ratio() for x in labels if x), default=0.0)
        context = " ".join(
            [*map(str, doc.get("typeName") or []), *map(str, doc.get("category") or []), *map(str, doc.get("comment") or [])]
        ).lower()
        person = any(x in context for x in ["person", "artist", "painter", "sculptor", "illustrator", "engraver", "printmaker"])
        candidates.append((similarity + (0.05 if person else 0), similarity, person, doc, labels[0]))
    if not candidates:
        return None
    _, similarity, person, doc, label = max(candidates, key=lambda x: x[0])
    if similarity < 0.68 or not person:
        return None
    categories = [str(x) for x in doc.get("category") or []]
    birth = next((int(m.group(1)) for x in categories if (m := re.search(r"Category:(\d{3,4})_births", x))), None)
    death = next((int(m.group(1)) for x in categories if (m := re.search(r"Category:(\d{3,4})_deaths", x))), None)
    comment = clean(" ".join(map(str, doc.get("comment") or [])))
    resource = (doc.get("resource") or doc.get("id") or [""])
    if isinstance(resource, list):
        resource = resource[0] if resource else ""
    return {
        "label": label, "birth_year": birth, "death_year": death,
        "description": comment, "external_url": str(resource),
        "external_id": str(resource).rsplit("/", 1)[-1] if resource else None,
        "match_confidence": round(similarity, 4),
    }
