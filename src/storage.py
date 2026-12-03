"""SQLite persistence for multi-city URL/headline deduplication and draft lifecycle."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Iterator, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from src.models import DraftRecord, DraftStatus, RawArticle, RewrittenPost

_TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "yclid",
    "fbclid",
    "gclid",
    "from",
    "referer",
    "ref",
}

_STOPWORDS = {
    "что", "как", "это", "для", "при", "под", "над", "без", "или", "уже",
    "еще", "ещё", "все", "всё", "всех", "его", "она", "они", "так", "где",
    "кто", "чем", "про", "после", "перед", "через", "около", "более", "менее",
    "было", "будет", "стало", "могут", "может", "время", "года", "году",
    "сообщил", "рассказал", "назвал", "заявил", "стали",
}


def canonicalize_url(url: str) -> str:
    """Normalize article URL by stripping tracking query parameters and fragments."""
    parsed = urlparse(url.strip())
    clean_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS and not k.lower().startswith("utm_")
    ]
    clean_path = parsed.path.rstrip("/") or "/"
    return urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            clean_path,
            "",
            urlencode(sorted(clean_query)),
            "",
        )
    )


def _stem_token(word: str) -> str:
    """Lightweight Russian prefix stemmer so inflected forms match across outlets."""
    return word[:5] if len(word) >= 6 else word


def normalize_title_tokens(title: str, city_name: str = "") -> set[str]:
    """Extract normalized event tokens from a headline, excluding stopwords and city name."""
    text = title.lower().replace("ё", "е")
    city_stems = {
        _stem_token(w)
        for w in re.findall(r"[а-яa-z0-9]+", city_name.lower().replace("ё", "е"))
        if len(w) >= 3
    }
    tokens: set[str] = set()
    for word in re.findall(r"[а-яa-z0-9]+", text):
        if len(word) < 3 or word in _STOPWORDS:
            continue
        stem = _stem_token(word)
        if stem in city_stems:
            continue
        tokens.add(stem)
    return tokens


def compute_title_similarity(title_a: str, title_b: str, city_name: str = "") -> float:
    """Compute similarity between two headlines using token Jaccard and sequence ratio."""
    tokens_a = normalize_title_tokens(title_a, city_name)
    tokens_b = normalize_title_tokens(title_b, city_name)
    if tokens_a and tokens_b:
        jaccard = len(tokens_a & tokens_b) / len(tokens_a | tokens_b)
    else:
        jaccard = 0.0

    clean_a = re.sub(r"\s+", " ", title_a.lower().replace("ё", "е")).strip()
    clean_b = re.sub(r"\s+", " ", title_b.lower().replace("ё", "е")).strip()
    seq_ratio = SequenceMatcher(None, clean_a, clean_b).ratio()
    return max(jaccard, seq_ratio * 0.9)


class NewsStorage:
    """SQLite database for seen articles and moderation drafts."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS seen_articles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    city_id TEXT NOT NULL,
                    canonical_url TEXT NOT NULL,
                    source_name TEXT NOT NULL,
                    title TEXT NOT NULL,
                    outcome TEXT NOT NULL DEFAULT 'seen',
                    created_at TEXT NOT NULL,
                    UNIQUE(city_id, canonical_url)
                );

                CREATE INDEX IF NOT EXISTS idx_seen_city_time
                ON seen_articles(city_id, created_at);

                CREATE TABLE IF NOT EXISTS drafts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    city_id TEXT NOT NULL,
                    city_name TEXT NOT NULL,
                    source_name TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    original_title TEXT NOT NULL,
                    original_body TEXT NOT NULL,
                    rewritten_title TEXT NOT NULL,
                    rewritten_body TEXT NOT NULL,
                    hashtags_json TEXT NOT NULL,
                    image_url TEXT,
                    image_path TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    moderation_message_id INTEGER,
                    error_message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    def is_duplicate(
        self,
        city_id: str,
        url: str,
        title: str,
        city_name: str = "",
        dedup_hours: int = 48,
        title_threshold: float = 0.58,
    ) -> tuple[bool, str]:
        """Return (True, reason) if URL was already seen or a very similar headline exists."""
        norm_url = canonicalize_url(url)
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=dedup_hours)).isoformat()

        with self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM seen_articles WHERE city_id = ? AND canonical_url = ?",
                (city_id, norm_url),
            ).fetchone()
            if row is not None:
                return True, "duplicate_url"

            recent = conn.execute(
                """
                SELECT title, source_name
                FROM seen_articles
                WHERE city_id = ? AND created_at >= ?
                ORDER BY id DESC
                LIMIT 200
                """,
                (city_id, cutoff),
            ).fetchall()

        for item in recent:
            score = compute_title_similarity(title, item["title"], city_name=city_name)
            if score >= title_threshold:
                return True, f"similar_title({score:.2f} vs {item['source_name']})"
        return False, ""

    def mark_seen(self, article: RawArticle, outcome: str = "seen") -> None:
        """Record an article URL/title so it will not be reprocessed."""
        norm_url = canonicalize_url(article.url)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO seen_articles
                (city_id, canonical_url, source_name, title, outcome, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    article.city_id,
                    norm_url,
                    article.source_name,
                    article.title,
                    outcome,
                    self._now_iso(),
                ),
            )

    def create_draft(
        self,
        article: RawArticle,
        city_name: str,
        rewritten: RewrittenPost,
        image_path: Optional[str],
        status: DraftStatus = DraftStatus.PENDING,
    ) -> DraftRecord:
        """Insert a rewritten post into the drafts queue and return the saved record."""
        now = self._now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO drafts (
                    city_id, city_name, source_name, source_url,
                    original_title, original_body,
                    rewritten_title, rewritten_body, hashtags_json,
                    image_url, image_path, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    article.city_id,
                    city_name,
                    article.source_name,
                    article.url,
                    article.title,
                    article.body or article.summary,
                    rewritten.title,
                    rewritten.body,
                    json.dumps(rewritten.hashtags, ensure_ascii=False),
                    article.image_url,
                    image_path,
                    status.value,
                    now,
                    now,
                ),
            )
            draft_id = int(cur.lastrowid)
        draft = self.get_draft(draft_id)
        assert draft is not None
        return draft

    def get_draft(self, draft_id: int) -> Optional[DraftRecord]:
        """Fetch a draft by ID."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        return self._row_to_draft(row) if row else None

    def list_drafts(self, status: Optional[DraftStatus] = None, limit: int = 50) -> list[DraftRecord]:
        """List drafts filtered optionally by status."""
        with self._connect() as conn:
            if status is None:
                rows = conn.execute(
                    "SELECT * FROM drafts ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM drafts WHERE status = ? ORDER BY id ASC LIMIT ?",
                    (status.value, limit),
                ).fetchall()
        return [self._row_to_draft(r) for r in rows]

    def get_recent_draft_titles(
        self,
        city_id: str,
        hours: int = 48,
        limit: int = 15,
    ) -> list[str]:
        """Fetch recent active/published post titles for a city to detect semantic duplicates."""
        if limit <= 0:
            return []
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT rewritten_title, original_title
                FROM drafts
                WHERE city_id = ?
                  AND status IN ('pending', 'approved', 'published')
                  AND created_at >= ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (city_id, cutoff, limit),
            ).fetchall()

        titles: list[str] = []
        for row in rows:
            rw = (row["rewritten_title"] or "").strip()
            orig = (row["original_title"] or "").strip()
            if rw and orig and rw != orig:
                titles.append(f"{rw} (исх.: {orig})")
            elif rw or orig:
                titles.append(rw or orig)
        return titles

    def update_draft_rewrite(self, draft_id: int, rewritten: RewrittenPost) -> Optional[DraftRecord]:
        """Replace rewritten title/body/hashtags on an existing draft."""
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE drafts
                SET rewritten_title = ?, rewritten_body = ?, hashtags_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    rewritten.title,
                    rewritten.body,
                    json.dumps(rewritten.hashtags, ensure_ascii=False),
                    self._now_iso(),
                    draft_id,
                ),
            )
        return self.get_draft(draft_id)

    def set_draft_status(
        self,
        draft_id: int,
        status: DraftStatus,
        error_message: Optional[str] = None,
    ) -> Optional[DraftRecord]:
        """Update draft lifecycle status."""
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE drafts
                SET status = ?, error_message = ?, updated_at = ?
                WHERE id = ?
                """,
                (status.value, error_message, self._now_iso(), draft_id),
            )
        return self.get_draft(draft_id)

    def set_moderation_message_id(self, draft_id: int, message_id: int) -> None:
        """Persist Telegram moderation message ID for the draft."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE drafts SET moderation_message_id = ?, updated_at = ? WHERE id = ?",
                (message_id, self._now_iso(), draft_id),
            )

    @staticmethod
    def _row_to_draft(row: sqlite3.Row) -> DraftRecord:
        return DraftRecord(
            id=row["id"],
            city_id=row["city_id"],
            city_name=row["city_name"],
            source_name=row["source_name"],
            source_url=row["source_url"],
            original_title=row["original_title"],
            original_body=row["original_body"],
            rewritten_title=row["rewritten_title"],
            rewritten_body=row["rewritten_body"],
            hashtags=json.loads(row["hashtags_json"] or "[]"),
            image_url=row["image_url"],
            image_path=row["image_path"],
            status=DraftStatus(row["status"]),
            moderation_message_id=row["moderation_message_id"],
            error_message=row["error_message"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
