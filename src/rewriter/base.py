"""Prompt construction, structured JSON parsing, and rewriter base interface."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from typing import Optional

from src.models import CityConfig, RawArticle, RewrittenPost


def build_prompts(
    article: RawArticle,
    city: CityConfig,
    variation_hint: str = "",
    recent_titles: Optional[list[str]] = None,
) -> tuple[str, str]:
    """Construct system and user prompts for city-focused filtering, semantic dedup, and rewriting."""
    region_part = f" ({city.region})" if city.region else ""
    extra_hint = f"\nДополнительное требование: {variation_hint}" if variation_hint else ""
    hashtags_hint = ", ".join(city.hashtags) if city.hashtags else f"#{city.name.replace(' ', '')}"

    system_prompt = (
        f"{city.style_prompt.strip()}\n\n"
        f"Целевой город канала: {city.name}{region_part}.\n"
        "Требования к ответу:\n"
        "1. Проверь, относится ли новость к целевому городу/региону и не является ли рекламой.\n"
        "2. Проверь по списку недавних новостей канала: если это по сути то же самое событие/инфоповод "
        "(даже написанное совсем другими словами), поставь is_duplicate: true и укажи заголовок совпавшей новости в duplicate_of.\n"
        "3. Если новость релевантна и уникальна — полностью перефразируй текст своими словами, сохраняя факты, цифры, даты и адреса.\n"
        "4. Не придумывай факты, которых нет в исходнике.\n"
        "5. Верни СТРОГО валидный JSON без пояснений вокруг со следующей структурой:\n"
        '{"is_relevant": true, "is_duplicate": false, "duplicate_of": "", "rejection_reason": "", '
        '"title": "Короткий заголовок", '
        '"body": "Переписанный текст поста (2-3 абзаца)", '
        f'"hashtags": {json.dumps(city.hashtags or [hashtags_hint], ensure_ascii=False)}}}'
        f"{extra_hint}"
    )

    source_text = (article.body or article.summary or "").strip()
    if len(source_text) > 4500:
        source_text = source_text[:4500] + "..."

    recent_block = ""
    if recent_titles:
        numbered = "\n".join(f"{idx}. {title}" for idx, title in enumerate(recent_titles, start=1))
        recent_block = (
            "\n\nНедавние новости, уже подготовленные/опубликованные для этого канала:\n"
            f"{numbered}"
        )

    user_prompt = (
        f"Источник: {article.source_name}\n"
        f"Исходный заголовок: {article.title}\n\n"
        f"Текст новости:\n{source_text}"
        f"{recent_block}"
    )
    return system_prompt, user_prompt


def parse_rewriter_json(
    raw_text: str,
    default_hashtags: list[str],
    fallback_title: str = "",
) -> RewrittenPost:
    """Parse LLM JSON output, tolerating Markdown code fences and minor surrounding text."""
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    else:
        obj_match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if obj_match:
            cleaned = obj_match.group(0)

    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            raw_tags = data.get("hashtags")
            hashtags = (
                [str(t).strip() for t in raw_tags if str(t).strip()]
                if isinstance(raw_tags, list)
                else list(default_hashtags)
            )
            return RewrittenPost(
                is_relevant=bool(data.get("is_relevant", True)),
                is_duplicate=bool(data.get("is_duplicate", False)),
                duplicate_of=str(data.get("duplicate_of") or "").strip(),
                rejection_reason=str(data.get("rejection_reason") or "").strip(),
                title=str(data.get("title") or fallback_title).strip(),
                body=str(data.get("body") or "").strip(),
                hashtags=hashtags,
            )
    except Exception:
        pass

    return RewrittenPost(
        is_relevant=True,
        title=fallback_title.strip(),
        body=raw_text.strip(),
        hashtags=list(default_hashtags),
    )


class BaseRewriter(ABC):
    """Abstract interface for news rewriter backends."""

    @abstractmethod
    def rewrite(
        self,
        article: RawArticle,
        city: CityConfig,
        variation_hint: str = "",
        recent_titles: Optional[list[str]] = None,
    ) -> RewrittenPost:
        """Filter, check semantic duplicates, and rewrite an article for the given city channel."""
