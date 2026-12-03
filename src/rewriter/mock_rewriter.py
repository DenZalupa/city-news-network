"""Offline mock rewriter for testing the scraping and moderation flow without LLM keys."""

from __future__ import annotations

from typing import Optional

from src.models import CityConfig, RawArticle, RewrittenPost
from src.rewriter.base import BaseRewriter


class MockRewriter(BaseRewriter):
    """Formats scraped articles cleanly without calling external LLM APIs."""

    def rewrite(
        self,
        article: RawArticle,
        city: CityConfig,
        variation_hint: str = "",
        recent_titles: Optional[list[str]] = None,
    ) -> RewrittenPost:
        raw_body = (article.body or article.summary or article.title).strip()
        snippet = raw_body[:650].rsplit(" ", 1)[0] + "..." if len(raw_body) > 650 else raw_body
        prefix = f"[{city.name} · тест] " if not variation_hint else f"[{city.name} · новая версия] "
        return RewrittenPost(
            is_relevant=True,
            title=f"{prefix}{article.title.strip()}",
            body=snippet,
            hashtags=list(city.hashtags),
        )
