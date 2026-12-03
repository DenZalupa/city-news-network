"""Multi-city scraping, deduplication, rewriting, image prep, and draft pipeline."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from src.models import AppSettings, CityConfig, DraftRecord, DraftStatus, RawArticle, SourceConfig
from src.moderation.telegram_bot import publish_draft_to_targets
from src.parser.fetcher import WebFetcher
from src.parser.html_extractor import enrich_article_from_html, extract_listing_articles
from src.parser.rss_parser import parse_rss_or_atom
from src.publishers.base import BasePublisher
from src.rewriter.base import BaseRewriter
from src.storage import NewsStorage

logger = logging.getLogger(__name__)


@dataclass
class PipelineStats:
    """Counters summarizing one pipeline execution pass."""

    cities_processed: int = 0
    articles_fetched: int = 0
    skipped_keyword: int = 0
    skipped_duplicate: int = 0
    skipped_semantic_duplicate: int = 0
    skipped_irrelevant: int = 0
    drafts_created: int = 0
    published_directly: int = 0
    errors: list[str] = field(default_factory=list)


def passes_keyword_filters(article: RawArticle, city: CityConfig) -> tuple[bool, str]:
    """Check exclude/include keyword filters before spending LLM tokens."""
    haystack = f"{article.title}\n{article.summary}\n{article.body}".lower().replace("ё", "е")

    for bad in city.keywords_exclude:
        needle = bad.strip().lower().replace("ё", "е")
        if needle and needle in haystack:
            return False, f"excluded_keyword:{bad}"

    if city.keywords_include:
        matched = any(
            kw.strip().lower().replace("ё", "е") in haystack
            for kw in city.keywords_include
            if kw.strip()
        )
        if not matched:
            return False, "missing_required_city_keyword"

    return True, ""


def fetch_source_articles(
    fetcher: WebFetcher,
    city_id: str,
    source: SourceConfig,
) -> list[RawArticle]:
    """Fetch and parse raw article stubs from one RSS or HTML source."""
    raw_bytes = fetcher.fetch_bytes(source.url, use_browser=source.use_browser)
    if source.type == "rss":
        return parse_rss_or_atom(
            xml_bytes=raw_bytes,
            city_id=city_id,
            source_name=source.name,
            feed_url=source.url,
        )
    if source.type == "html":
        return extract_listing_articles(
            html_bytes=raw_bytes,
            city_id=city_id,
            source=source,
        )
    raise ValueError(f"Unsupported source type: {source.type}")


def run_pipeline_cycle(
    settings: AppSettings,
    cities: Iterable[CityConfig],
    storage: NewsStorage,
    rewriter: BaseRewriter,
    fetcher: WebFetcher,
    publishers: Optional[list[BasePublisher]] = None,
    auto_publish: bool = False,
    city_filter: Optional[str] = None,
    base_dir: Optional[Path] = None,
) -> tuple[PipelineStats, list[DraftRecord]]:
    """Run one complete parse -> dedup -> enrich -> rewrite -> draft cycle across enabled cities."""
    root = base_dir or Path.cwd()
    media_root = Path(settings.media_dir)
    if not media_root.is_absolute():
        media_root = root / media_root

    stats = PipelineStats()
    created_drafts: list[DraftRecord] = []

    for city in cities:
        if not city.enabled:
            continue
        if city_filter and city.id != city_filter:
            continue

        stats.cities_processed += 1
        city_created = 0

        for source in city.sources:
            if not source.enabled or city_created >= city.max_items_per_run:
                continue

            try:
                items = fetch_source_articles(fetcher, city.id, source)
            except Exception as exc:
                msg = f"[{city.id}/{source.name}] source fetch failed: {exc}"
                logger.warning(msg)
                stats.errors.append(msg)
                continue

            source_created = 0
            for stub in items:
                if city_created >= city.max_items_per_run or source_created >= city.max_items_per_source:
                    break

                stats.articles_fetched += 1

                ok_kw, kw_reason = passes_keyword_filters(stub, city)
                if not ok_kw:
                    stats.skipped_keyword += 1
                    storage.mark_seen(stub, outcome=kw_reason)
                    continue

                is_dup, dup_reason = storage.is_duplicate(
                    city_id=city.id,
                    url=stub.url,
                    title=stub.title,
                    city_name=city.name,
                    dedup_hours=settings.dedup_hours,
                    title_threshold=settings.dedup_title_threshold,
                )
                if is_dup:
                    stats.skipped_duplicate += 1
                    logger.debug("Duplicate skipped (%s): %s", dup_reason, stub.title)
                    continue

                article = stub
                if source.fetch_full_article:
                    try:
                        page_bytes = fetcher.fetch_bytes(stub.url, use_browser=source.use_browser)
                        article = enrich_article_from_html(stub, page_bytes, source)
                    except Exception as exc:
                        logger.info("Full article fetch failed for %s (%s); using feed summary", stub.url, exc)

                ok_full_kw, full_kw_reason = passes_keyword_filters(article, city)
                if not ok_full_kw:
                    stats.skipped_keyword += 1
                    storage.mark_seen(article, outcome=full_kw_reason)
                    continue

                recent_titles = (
                    storage.get_recent_draft_titles(
                        city_id=city.id,
                        hours=settings.dedup_hours,
                        limit=settings.semantic_dedup_limit,
                    )
                    if settings.semantic_dedup_limit > 0
                    else []
                )

                try:
                    rewritten = rewriter.rewrite(
                        article,
                        city,
                        recent_titles=recent_titles,
                    )
                except Exception as exc:
                    msg = f"[{city.id}/{source.name}] LLM rewrite failed for {article.url}: {exc}"
                    logger.warning(msg)
                    stats.errors.append(msg)
                    continue

                if rewritten.is_duplicate:
                    stats.skipped_semantic_duplicate += 1
                    storage.mark_seen(article, outcome="semantic_duplicate")
                    logger.info(
                        "LLM filtered semantic duplicate: %s (matches: %s)",
                        article.title,
                        rewritten.duplicate_of,
                    )
                    continue

                if not rewritten.is_relevant:
                    stats.skipped_irrelevant += 1
                    storage.mark_seen(article, outcome="irrelevant")
                    logger.info("LLM filtered out irrelevant article: %s (%s)", article.title, rewritten.rejection_reason)
                    continue

                image_path: Optional[str] = None
                img_candidates = list(article.image_candidates)
                if article.image_url and article.image_url not in img_candidates:
                    img_candidates.insert(0, article.image_url)

                for candidate_url in img_candidates[:3]:
                    saved = fetcher.download_and_prepare_image(
                        image_url=candidate_url,
                        output_dir=media_root / city.id,
                        min_width=settings.min_image_width,
                        min_height=settings.min_image_height,
                        referer=article.url,
                    )
                    if saved is not None:
                        image_path = str(saved)
                        article = article.model_copy(update={"image_url": candidate_url})
                        break

                draft = storage.create_draft(
                    article=article,
                    city_name=city.name,
                    rewritten=rewritten,
                    image_path=image_path,
                    status=DraftStatus.APPROVED if auto_publish else DraftStatus.PENDING,
                )
                storage.mark_seen(article, outcome="drafted")
                created_drafts.append(draft)
                stats.drafts_created += 1
                city_created += 1
                source_created += 1

                if auto_publish and publishers:
                    results = publish_draft_to_targets(draft, city, publishers, storage)
                    if any(r.success for r in results):
                        stats.published_directly += 1

    return stats, created_drafts
