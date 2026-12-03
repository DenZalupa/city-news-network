"""Typed data models for configuration, scraped news, drafts, and publishing."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field


class SourceConfig(BaseModel):
    """Configuration for a single news source (RSS feed or HTML listing)."""

    name: str
    type: Literal["rss", "html"] = "rss"
    url: str
    enabled: bool = True
    fetch_full_article: bool = True
    use_browser: bool = False
    # Optional custom XPath selectors for non-standard sites
    item_xpath: Optional[str] = None
    title_xpath: Optional[str] = None
    link_xpath: Optional[str] = None
    body_xpath: Optional[str] = None
    image_xpath: Optional[str] = None


class CityConfig(BaseModel):
    """Configuration for one city channel in the network."""

    id: str
    name: str
    region: str = ""
    enabled: bool = True
    max_items_per_run: int = 8
    max_items_per_source: int = 2
    keywords_exclude: list[str] = Field(default_factory=list)
    keywords_include: list[str] = Field(default_factory=list)
    hashtags: list[str] = Field(default_factory=list)
    style_prompt: str = (
        "Перепиши новость кратко, ясно и живо для городского новостного канала."
    )
    max_chat_id: str = ""
    telegram_bridge_chat_id: str = ""
    sources: list[SourceConfig] = Field(default_factory=list)


class AppSettings(BaseModel):
    """Runtime settings loaded from environment variables."""

    llm_provider: Literal["yandex", "gigachat", "mock"] = "yandex"
    yandex_folder_id: str = ""
    yandex_api_key: str = ""
    yandex_iam_token: str = ""
    yandex_model: str = "yandexgpt-lite"

    gigachat_credentials: str = ""
    gigachat_scope: str = "GIGACHAT_API_PERS"
    gigachat_model: str = "GigaChat-2"
    gigachat_verify_ssl: str = "false"

    tg_mod_bot_token: str = ""
    tg_mod_chat_id: str = ""
    tg_bridge_bot_token: str = ""

    publishers: list[str] = Field(default_factory=lambda: ["local_export"])
    export_dir: str = "ready_posts"

    max_bot_token: str = ""
    max_api_base_url: str = "https://platform-api2.max.ru"
    max_ca_bundle: str = ""

    db_path: str = "data/news_network.db"
    media_dir: str = "data/media"
    poll_interval_minutes: int = 15
    min_image_width: int = 400
    min_image_height: int = 250
    dedup_hours: int = 48
    dedup_title_threshold: float = 0.58
    semantic_dedup_limit: int = 15


class RawArticle(BaseModel):
    """Normalized news item extracted from RSS or HTML."""

    city_id: str
    source_name: str
    url: str
    title: str
    summary: str = ""
    body: str = ""
    image_url: Optional[str] = None
    image_candidates: list[str] = Field(default_factory=list)
    published_at: Optional[datetime] = None


class RewrittenPost(BaseModel):
    """Structured LLM output for a news post."""

    is_relevant: bool = True
    is_duplicate: bool = False
    duplicate_of: str = ""
    rejection_reason: str = ""
    title: str = ""
    body: str = ""
    hashtags: list[str] = Field(default_factory=list)

    def format_text(self, source_url: str = "", include_source: bool = False) -> str:
        """Render clean post text ready for MAX/Telegram."""
        parts: list[str] = []
        if self.title.strip():
            parts.append(self.title.strip())
        if self.body.strip():
            parts.append(self.body.strip())
        if self.hashtags:
            tags = " ".join(
                tag if tag.startswith("#") else f"#{tag}"
                for tag in self.hashtags
                if tag.strip()
            )
            if tags:
                parts.append(tags)
        if include_source and source_url:
            parts.append(f"Источник: {source_url}")
        return "\n\n".join(parts)


class DraftStatus(str, Enum):
    """Lifecycle states of a prepared post draft."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    PUBLISHED = "published"
    FAILED = "failed"


class DraftRecord(BaseModel):
    """Stored post draft ready for moderation and publishing."""

    id: int
    city_id: str
    city_name: str
    source_name: str
    source_url: str
    original_title: str
    original_body: str
    rewritten_title: str
    rewritten_body: str
    hashtags: list[str] = Field(default_factory=list)
    image_url: Optional[str] = None
    image_path: Optional[str] = None
    status: DraftStatus = DraftStatus.PENDING
    moderation_message_id: Optional[int] = None
    error_message: Optional[str] = None
    created_at: str = ""
    updated_at: str = ""

    def to_rewritten_post(self) -> RewrittenPost:
        return RewrittenPost(
            is_relevant=True,
            title=self.rewritten_title,
            body=self.rewritten_body,
            hashtags=self.hashtags,
        )
