"""
한국 보수 정치 뉴스 수집 API
- POST /news/fetch : RSS 피드에서 최근 N시간 한국 보수 정치 뉴스 수집
  - fetch_type: "all" | "general" | "editorial"
"""

import asyncio
import os
import re
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional, Literal
from urllib.parse import quote_plus

import feedparser
import httpx
import yaml
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter(prefix="/news", tags=["news"])

CONFIG_DIR = Path(os.getenv("CONFIG_DIR", str(Path(__file__).resolve().parent.parent / "config")))
SOURCES_FILE = CONFIG_DIR / "news_sources.yaml"
HUGO_CONTENT_DIR = Path(os.getenv("HUGO_CONTENT_DIR", "/home/sangjo.kim/sbeo-studio/sbeo-joe.github.io/content"))


# ─── 모델 ──────────────────────────────────────────────────────────────────────

class Article(BaseModel):
    title: str
    url: str
    source_name: str
    language: str
    keyword: str
    published_at: str
    snippet: str
    image_url: Optional[str] = None
    article_type: str = "general"          # "general" | "editorial"
    conservatism_level: str = "보수"        # "극보수" | "보수" | "중도보수"
    media_name: str = ""                   # 조선일보, 동아일보, ...


class NewsFetchResponse(BaseModel):
    articles: list[Article]
    count: int
    keywords_used: list[str]
    sources_used: list[str]
    recent_post_titles: list[str]


class NewsFetchRequest(BaseModel):
    hours: int = 24
    max_per_keyword: int = 5
    fetch_type: str = "all"   # "all" | "general" | "editorial"


# ─── 엔드포인트 ────────────────────────────────────────────────────────────────

@router.post("/fetch", response_model=NewsFetchResponse)
async def fetch_news(request: NewsFetchRequest):
    """config/news_sources.yaml의 보수 정치 RSS 피드에서 뉴스 수집"""
    sources = _load_sources()

    if not sources:
        raise HTTPException(status_code=400, detail=f"활성화된 소스 없음: {SOURCES_FILE}")

    # fetch_type 필터링
    if request.fetch_type != "all":
        sources = [s for s in sources if s.get("article_type", "general") == request.fetch_type]

    cutoff = datetime.now(timezone.utc) - timedelta(hours=request.hours)

    tasks = []
    all_keywords_used: set[str] = set()
    for source in sources:
        url_template = source.get("url_template", "")
        if "{keyword}" in url_template:
            for keyword in source.get("keywords", []):
                all_keywords_used.add(keyword)
                tasks.append(_fetch_rss(source, keyword, cutoff, request.max_per_keyword))
        else:
            tasks.append(_fetch_rss(source, "", cutoff, request.max_per_keyword))

    results = await asyncio.gather(*tasks, return_exceptions=True)

    seen_urls: set[str] = set()
    all_articles: list[Article] = []

    for result in results:
        if isinstance(result, Exception):
            continue
        for article in result:
            if article.url not in seen_urls:
                seen_urls.add(article.url)
                all_articles.append(article)

    # 북한 관련 기사 최상단 정렬
    nk_keywords = {"북한", "북핵", "김정은", "대북", "탈북", "미사일", "핵", "남북", "조선민주주의"}

    def _priority_key(a: Article):
        is_nk = any(kw in a.title or kw in a.snippet for kw in nk_keywords)
        is_editorial = a.article_type == "editorial"
        return (0 if is_nk else 1, 0 if is_editorial else 1, a.published_at)

    all_articles.sort(key=_priority_key, reverse=False)
    # published_at 내림차순은 같은 priority 내에서 최신순 유지
    all_articles.sort(key=lambda a: (
        0 if any(kw in a.title or kw in a.snippet for kw in nk_keywords) else 1,
        a.published_at
    ), reverse=False)

    recent_titles = _get_recent_post_titles(days=3)

    return NewsFetchResponse(
        articles=all_articles,
        count=len(all_articles),
        keywords_used=sorted(all_keywords_used),
        sources_used=[s["name"] for s in sources],
        recent_post_titles=recent_titles,
    )


# ─── 내부 유틸 ─────────────────────────────────────────────────────────────────

def _load_sources() -> list[dict]:
    if not SOURCES_FILE.exists():
        raise HTTPException(status_code=500, detail=f"소스 파일 없음: {SOURCES_FILE}")
    with open(SOURCES_FILE, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return [s for s in data.get("sources", []) if s.get("enabled", True)]


async def _resolve_url(url: str) -> Optional[str]:
    if "news.google.com" in url:
        return url
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True, max_redirects=5) as client:
            resp = await client.head(url, headers=headers)
            if resp.status_code == 405:
                resp = await client.get(url, headers=headers)
            if resp.status_code >= 400:
                return None
            return str(resp.url)
    except Exception:
        return None


async def _fetch_rss(
    source: dict,
    keyword: str,
    cutoff: datetime,
    max_per_keyword: int,
) -> list[Article]:
    url_template = source.get("url_template", "")
    feed_url = url_template.replace("{keyword}", quote_plus(keyword))

    user_agent = source.get("user_agent", "Mozilla/5.0 (compatible; KrPoliticsBot/1.0)")

    try:
        loop = asyncio.get_event_loop()
        feed = await loop.run_in_executor(
            None, lambda: feedparser.parse(feed_url, agent=user_agent)
        )
    except Exception:
        return []

    article_type = source.get("article_type", "general")
    conservatism_level = source.get("conservatism_level", "보수")
    media_name = source.get("media_name", source.get("name", ""))

    articles: list[Article] = []

    for entry in feed.entries:
        pub_time = _parse_published(entry)
        if pub_time is None:
            continue
        if pub_time < cutoff:
            continue

        title = entry.get("title", "").strip()
        link = entry.get("link", "").strip()
        snippet = _extract_snippet(entry)

        if not title or not link:
            continue

        resolved = await _resolve_url(link)
        if not resolved:
            continue

        articles.append(Article(
            title=title,
            url=resolved,
            source_name=source["name"],
            language=source.get("language", "ko"),
            keyword=keyword,
            published_at=pub_time.isoformat(),
            snippet=snippet,
            image_url=_extract_image(entry),
            article_type=article_type,
            conservatism_level=conservatism_level,
            media_name=media_name,
        ))

        if len(articles) >= max_per_keyword:
            break

    return articles


def _parse_published(entry) -> Optional[datetime]:
    published = entry.get("published_parsed") or entry.get("updated_parsed")
    if published is None:
        return None
    try:
        dt = datetime(*published[:6], tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _extract_image(entry) -> Optional[str]:
    media = entry.get("media_content", [])
    if media and isinstance(media, list):
        url = media[0].get("url", "")
        if url:
            return url
    thumb = entry.get("media_thumbnail", [])
    if thumb and isinstance(thumb, list):
        url = thumb[0].get("url", "")
        if url:
            return url
    for enc in entry.get("enclosures", []):
        mime = enc.get("type", "")
        if mime.startswith("image/"):
            return enc.get("href") or enc.get("url") or ""
    return None


def _extract_snippet(entry) -> str:
    raw = entry.get("summary", "") or entry.get("description", "")
    if not raw:
        return ""
    clean = re.sub(r"<[^>]+>", " ", raw)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean[:500]


def _get_recent_post_titles(days: int = 3) -> list[str]:
    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=days)).date()
    titles: list[str] = []
    posts_dir = HUGO_CONTENT_DIR / "posts" / "kr-politics-conservative"
    if not posts_dir.exists():
        return titles

    date_pat = re.compile(r"^(\d{4}-\d{2}-\d{2})-.*\.ko\.md$")
    for md_file in posts_dir.rglob("*.ko.md"):
        m = date_pat.match(md_file.name)
        if not m:
            continue
        try:
            if datetime.strptime(m.group(1), "%Y-%m-%d").date() < cutoff_date:
                continue
            content = md_file.read_text(encoding="utf-8")
            fm_match = re.match(r"^---\n(.*?)\n---", content, re.DOTALL)
            if not fm_match:
                continue
            fm = yaml.safe_load(fm_match.group(1))
            if isinstance(fm, dict) and fm.get("title"):
                titles.append(fm["title"])
        except Exception:
            continue
    return titles
