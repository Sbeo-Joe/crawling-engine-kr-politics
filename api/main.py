"""
KR Politics Crawling Engine API (Port 8004)
- POST /news/fetch       : 한국 보수 정치 뉴스 RSS 수집
- POST /url-dedup/check  : URL 처리 여부 확인
- POST /url-dedup/mark   : URL 처리 완료 표시
- GET  /health           : 헬스 체크
"""

import os
import sqlite3
import threading
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from pydantic import BaseModel

# ─── 설정 ──────────────────────────────────────────────────────────────────────
PORT = int(os.getenv("PORT", "8004"))
CONFIG_DIR = Path(os.getenv("CONFIG_DIR", str(Path(__file__).resolve().parent.parent / "config")))
HUGO_CONTENT_DIR = Path(os.getenv("HUGO_CONTENT_DIR", "/home/sangjo.kim/sbeo-studio/sbeo-joe.github.io/content"))
DEDUP_DB_PATH = Path(os.getenv("DEDUP_DB_PATH", str(Path(__file__).resolve().parent.parent / "data" / "processed_urls.db")))

_db_lock = threading.Lock()

DEDUP_DB_PATH.parent.mkdir(parents=True, exist_ok=True)

# ─── 앱 초기화 ────────────────────────────────────────────────────────────────
app = FastAPI(
    title="KR Politics Crawling Engine API",
    version="1.0.0",
    description="한국 보수 정치 뉴스 수집 API",
)


@app.on_event("startup")
async def startup_event():
    _init_dedup_db()
    print(f"[Startup] URL dedup DB initialized: {DEDUP_DB_PATH}")
    print(f"[Startup] Config dir: {CONFIG_DIR}")
    print(f"[Startup] Hugo content dir: {HUGO_CONTENT_DIR}")


from news_router import router as news_router
app.include_router(news_router)


# ─── 모델 ──────────────────────────────────────────────────────────────────────

class UrlDedupCheckRequest(BaseModel):
    url: str


class UrlDedupCheckResponse(BaseModel):
    url: str
    processed: bool
    processed_at: Optional[str] = None
    slug: Optional[str] = None


class UrlDedupMarkRequest(BaseModel):
    url: str
    slug: Optional[str] = None


# ─── 헬스 체크 ────────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {
        "status": "ok",
        "port": PORT,
        "config_dir": str(CONFIG_DIR),
        "hugo_content_dir": str(HUGO_CONTENT_DIR),
        "dedup_db": str(DEDUP_DB_PATH),
    }


# ─── URL 중복 방지 ────────────────────────────────────────────────────────────

def _init_dedup_db():
    with _db_lock:
        conn = sqlite3.connect(str(DEDUP_DB_PATH))
        conn.execute("""
            CREATE TABLE IF NOT EXISTS processed_urls (
                url TEXT PRIMARY KEY,
                processed_at TEXT NOT NULL,
                slug TEXT
            )
        """)
        conn.commit()
        conn.close()


@app.post("/url-dedup/check", response_model=UrlDedupCheckResponse)
async def check_url(request: UrlDedupCheckRequest):
    with _db_lock:
        conn = sqlite3.connect(str(DEDUP_DB_PATH))
        row = conn.execute(
            "SELECT processed_at, slug FROM processed_urls WHERE url = ?",
            (request.url,)
        ).fetchone()
        conn.close()
    if row:
        return UrlDedupCheckResponse(url=request.url, processed=True, processed_at=row[0], slug=row[1])
    return UrlDedupCheckResponse(url=request.url, processed=False)


@app.post("/url-dedup/mark")
async def mark_url(request: UrlDedupMarkRequest):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    with _db_lock:
        conn = sqlite3.connect(str(DEDUP_DB_PATH))
        conn.execute(
            "INSERT OR REPLACE INTO processed_urls (url, processed_at, slug) VALUES (?, ?, ?)",
            (request.url, now, request.slug)
        )
        conn.commit()
        conn.close()
    return {"ok": True, "url": request.url, "processed_at": now}
