from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .database import Database


AMAZON_HOST = "www.amazon.ca"
CACHE_DAYS = 7

# Only generic merchandising phrases are retained. Brand names, artist names,
# dimensions and material/printing claims are deliberately not used as prompts.
SAFE_PHRASES = [
    "wall art print",
    "art print",
    "wall art",
    "wall decor",
    "poster print",
    "nature wall art",
    "botanical wall art",
    "landscape wall art",
    "animal wall art",
    "vintage wall art",
    "classic wall art",
    "rustic wall decor",
    "farmhouse wall decor",
    "french country wall decor",
    "cottagecore wall decor",
    "gallery wall art",
    "aesthetic wall decor",
    "antique wall decor",
    "moody wall decor",
    "living room decor",
    "bedroom decor",
    "office decor",
    "bathroom decor",
    "kitchen decor",
    "unframed poster",
    "unframed wall art",
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_amazon_query(analysis: dict) -> str:
    style = (analysis.get("style_tags") or ["vintage art"])[0]
    user_tags = analysis.get("user_tags") or []
    subjects = user_tags or analysis.get("subject_tags") or ["fine art"]
    # Two human-supplied subject descriptors make the query more specific without
    # re-introducing the source artwork title.
    subject = " ".join(str(x) for x in subjects[:2] if x) if user_tags else str(subjects[0])
    words = re.sub(r"[^a-zA-Z0-9 -]+", " ", f"{style} {subject} wall art poster")
    return re.sub(r"\s+", " ", words).strip().lower()


def search_url(query: str) -> str:
    return f"https://{AMAZON_HOST}/s?{urllib.parse.urlencode({'k': query})}"


def extract_phrases(titles: list[str]) -> list[dict]:
    normalized = [re.sub(r"\s+", " ", x).lower() for x in titles]
    counts = Counter()
    for phrase in SAFE_PHRASES:
        pattern = re.compile(rf"(?<![a-z]){re.escape(phrase)}(?![a-z])")
        counts[phrase] = sum(1 for title in normalized if pattern.search(title))
    return [
        {"term": phrase, "count": count}
        for phrase, count in sorted(counts.items(), key=lambda x: (-x[1], SAFE_PHRASES.index(x[0])))
        if count
    ]


class BrowserProxyAmazonCollector:
    """Collect visible Amazon.ca result titles through the user's existing Chrome.

    The optional local browser proxy is preferred because ordinary HTTP requests
    to Amazon frequently receive an interstitial rather than search results.
    """

    def __init__(self, base_url: str | None = None):
        self.base_url = (base_url or os.environ.get("SMITHSONIAN_BROWSER_PROXY") or "http://127.0.0.1:3456").rstrip("/")

    def _request(self, path: str, method: str = "GET", body: str | None = None, timeout: int = 25) -> dict:
        request = urllib.request.Request(
            self.base_url + path,
            data=body.encode("utf-8") if body is not None else None,
            method=method,
            headers={"Content-Type": "text/plain; charset=utf-8"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    def collect(self, query: str, max_results: int = 24) -> tuple[list[dict], str]:
        source = search_url(query)
        target_id = None
        try:
            created = self._request("/new", "POST", source, timeout=45)
            target_id = str(created["targetId"])
            for _ in range(16):
                info = self._request(f"/info?target={urllib.parse.quote(target_id)}")
                if info.get("ready") in {"interactive", "complete"}:
                    break
                time.sleep(0.5)
            time.sleep(2.0)
            expression = r'''JSON.stringify([...document.querySelectorAll('[data-component-type="s-search-result"]')]
              .slice(0,%d).map(x=>({asin:x.getAttribute('data-asin')||'',
              title:(x.querySelector('h2')?.innerText||'').trim()})).filter(x=>x.title))''' % max_results
            result = self._request(
                f"/eval?target={urllib.parse.quote(target_id)}", "POST", expression, timeout=40
            )
            items = json.loads(result.get("value") or "[]")
            clean = []
            seen = set()
            for item in items:
                title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()
                asin = re.sub(r"[^A-Z0-9]", "", str(item.get("asin") or "").upper())
                if not title or title in seen:
                    continue
                seen.add(title)
                clean.append(
                    {
                        "asin": asin,
                        "title": title,
                        "url": f"https://{AMAZON_HOST}/dp/{asin}" if asin else "",
                    }
                )
            if not clean:
                raise RuntimeError("Amazon page returned no product titles")
            return clean, source
        except (urllib.error.URLError, TimeoutError, KeyError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"local Chrome browser connector unavailable: {exc}") from exc
        finally:
            if target_id:
                try:
                    self._request(f"/close?target={urllib.parse.quote(target_id)}", timeout=10)
                except Exception:
                    pass


class PlaywrightAmazonCollector:
    """Standalone fallback that drives the locally installed Chrome browser."""

    def collect(self, query: str, max_results: int = 24) -> tuple[list[dict], str]:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError("Playwright is not installed; run pip install -r requirements.txt") from exc
        source = search_url(query)
        headless = os.environ.get("SMITHSONIAN_AMAZON_HEADLESS", "1") != "0"
        try:
            with sync_playwright() as playwright:
                browser = None
                last_error = None
                for channel in ["chrome", "msedge"]:
                    try:
                        browser = playwright.chromium.launch(
                            channel=channel,
                            headless=headless,
                            args=["--disable-blink-features=AutomationControlled"],
                        )
                        break
                    except Exception as exc:
                        last_error = exc
                if browser is None:
                    raise RuntimeError(f"Chrome or Edge could not be launched: {last_error}")
                try:
                    page = browser.new_page(
                        viewport={"width": 1440, "height": 1000},
                        locale="en-CA",
                    )
                    page.goto(source, wait_until="domcontentloaded", timeout=60_000)
                    try:
                        page.wait_for_selector(
                            '[data-component-type="s-search-result"]', timeout=15_000
                        )
                    except Exception:
                        pass
                    rows = page.locator('[data-component-type="s-search-result"]').evaluate_all(
                        """(els, limit) => els.slice(0,limit).map(x => ({
                           asin:x.getAttribute('data-asin')||'',
                           title:(x.querySelector('h2')?.innerText||'').trim()
                        })).filter(x=>x.title)""",
                        max_results,
                    )
                    clean = []
                    seen = set()
                    for item in rows:
                        title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()
                        asin = re.sub(r"[^A-Z0-9]", "", str(item.get("asin") or "").upper())
                        if not title or title in seen:
                            continue
                        seen.add(title)
                        clean.append(
                            {
                                "asin": asin,
                                "title": title,
                                "url": f"https://{AMAZON_HOST}/dp/{asin}" if asin else "",
                            }
                        )
                    if not clean:
                        page_text = page.locator("body").inner_text(timeout=5000).lower()
                        reason = "Amazon verification page" if "captcha" in page_text else "no product titles"
                        raise RuntimeError(reason)
                    return clean, source
                finally:
                    browser.close()
        except Exception as exc:
            raise RuntimeError(f"standalone Chrome Amazon collection failed: {exc}") from exc


class AutomaticAmazonCollector:
    def collect(self, query: str, max_results: int = 24) -> tuple[list[dict], str]:
        errors = []
        for collector in [BrowserProxyAmazonCollector(), PlaywrightAmazonCollector()]:
            try:
                return collector.collect(query, max_results=max_results)
            except Exception as exc:
                errors.append(str(exc))
        raise RuntimeError("; ".join(errors))


def _fresh(collected_at: str) -> bool:
    try:
        parsed = datetime.fromisoformat(collected_at.replace("Z", "+00:00"))
        return parsed >= datetime.now(timezone.utc) - timedelta(days=CACHE_DAYS)
    except (TypeError, ValueError):
        return False


def research_for_object(
    root: Path,
    object_id: str,
    analysis: dict,
    force: bool = False,
    collector: BrowserProxyAmazonCollector | None = None,
) -> dict:
    query = build_amazon_query(analysis)
    url = search_url(query)
    db = Database(root / "data" / "smithsonian_open_access.sqlite3")
    try:
        cached = db.conn.execute("SELECT * FROM amazon_search_cache WHERE query=?", (query,)).fetchone()
        items: list[dict] = []
        phrases: list[dict] = []
        status = "cached"
        error = None
        collected_at = utc_now()
        if cached and not force and cached["status"] == "ok" and _fresh(cached["collected_at"]):
            items = json.loads(cached["titles_json"] or "[]")
            phrases = json.loads(cached["phrases_json"] or "[]")
            collected_at = cached["collected_at"]
        else:
            try:
                items, url = (collector or AutomaticAmazonCollector()).collect(query)
                phrases = extract_phrases([x["title"] for x in items])
                status = "live"
                collected_at = utc_now()
                db.conn.execute(
                    """INSERT INTO amazon_search_cache(
                         query,source_url,titles_json,phrases_json,result_count,status,error,collected_at)
                       VALUES(?,?,?,?,?,'ok',NULL,?)
                       ON CONFLICT(query) DO UPDATE SET source_url=excluded.source_url,
                         titles_json=excluded.titles_json,phrases_json=excluded.phrases_json,
                         result_count=excluded.result_count,status='ok',error=NULL,
                         collected_at=excluded.collected_at""",
                    (query, url, json.dumps(items, ensure_ascii=False), json.dumps(phrases), len(items), collected_at),
                )
            except Exception as exc:
                error = str(exc)
                if cached and cached["status"] == "ok":
                    items = json.loads(cached["titles_json"] or "[]")
                    phrases = json.loads(cached["phrases_json"] or "[]")
                    collected_at = cached["collected_at"]
                    status = "stale_cache"
                else:
                    status = "unavailable"
                    db.conn.execute(
                        """INSERT INTO amazon_search_cache(
                             query,source_url,titles_json,phrases_json,result_count,status,error,collected_at)
                           VALUES(?,?, '[]','[]',0,'error',?,?)
                           ON CONFLICT(query) DO UPDATE SET status='error',error=excluded.error,
                             collected_at=excluded.collected_at""",
                        (query, url, error[:1000], collected_at),
                    )

        sample_titles = [x["title"] for x in items[:8]]
        db.conn.execute(
            """INSERT INTO title_research(
                 object_id,query,source_url,sample_count,sample_titles_json,
                 phrases_json,source_status,collected_at)
               VALUES(?,?,?,?,?,?,?,?)
               ON CONFLICT(object_id) DO UPDATE SET query=excluded.query,
                 source_url=excluded.source_url,sample_count=excluded.sample_count,
                 sample_titles_json=excluded.sample_titles_json,phrases_json=excluded.phrases_json,
                 source_status=excluded.source_status,collected_at=excluded.collected_at""",
            (
                object_id,
                query,
                url,
                len(items),
                json.dumps(sample_titles, ensure_ascii=False),
                json.dumps(phrases),
                status,
                collected_at,
            ),
        )
        db.conn.commit()
        return {
            "query": query,
            "source_url": url,
            "sample_count": len(items),
            "sample_titles": sample_titles,
            "phrases": phrases,
            "source_status": status,
            "error": error,
            "collected_at": collected_at,
        }
    finally:
        db.close()
