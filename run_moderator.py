"""CLI runner for the Telegram pre-moderation bot (with optional integrated scraper loop)."""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from src.config_loader import load_cities, load_settings
from src.moderation.telegram_bot import run_moderation_loop
from src.parser.fetcher import WebFetcher
from src.pipeline import run_pipeline_cycle
from src.publishers import create_publishers
from src.rewriter import create_rewriter
from src.rewriter.mock_rewriter import MockRewriter
from src.storage import NewsStorage


def main() -> None:
    parser = argparse.ArgumentParser(description="City News Network Telegram Moderation Bot")
    parser.add_argument("--config", default="config/cities.yaml", help="Path to cities.yaml")
    parser.add_argument(
        "--with-pipeline",
        action="store_true",
        help="Also run news scraping + rewriting periodically in the same process",
    )
    parser.add_argument("--city", default=None, help="Filter pipeline to one city id")
    parser.add_argument("--dry-run", action="store_true", help="Use MockRewriter instead of LLM API")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    base_dir = Path(__file__).resolve().parent
    settings = load_settings(base_dir=base_dir)
    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = base_dir / config_path
    cities = load_cities(config_path)
    cities_by_id = {c.id: c for c in cities}

    db_path = Path(settings.db_path)
    if not db_path.is_absolute():
        db_path = base_dir / db_path
    storage = NewsStorage(db_path)

    rewriter = MockRewriter() if args.dry_run else create_rewriter(settings)
    publishers = create_publishers(settings, base_dir=base_dir)
    fetcher = WebFetcher()

    pipeline_cb = None
    if args.with_pipeline:

        def _pipeline_step() -> None:
            stats, _ = run_pipeline_cycle(
                settings=settings,
                cities=cities,
                storage=storage,
                rewriter=rewriter,
                fetcher=fetcher,
                city_filter=args.city,
                base_dir=base_dir,
            )
            logging.info(
                "Pipeline pass: fetched=%d, new_drafts=%d, dup=%d",
                stats.articles_fetched,
                stats.drafts_created,
                stats.skipped_duplicate,
            )

        pipeline_cb = _pipeline_step

    asyncio.run(
        run_moderation_loop(
            settings=settings,
            cities_by_id=cities_by_id,
            storage=storage,
            rewriter=rewriter,
            publishers=publishers,
            pipeline_callback=pipeline_cb,
        )
    )


if __name__ == "__main__":
    main()
