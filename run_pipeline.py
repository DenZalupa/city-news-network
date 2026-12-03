"""CLI runner for scraping, deduplicating, rewriting, and publishing/queuing news."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time
from pathlib import Path

from src.config_loader import load_cities, load_settings
from src.moderation.telegram_bot import dispatch_unnotified_drafts
from src.parser.fetcher import WebFetcher
from src.pipeline import run_pipeline_cycle
from src.publishers import create_publishers
from src.publishers.max_bot import MaxBotPublisher
from src.rewriter import create_rewriter
from src.rewriter.mock_rewriter import MockRewriter
from src.storage import NewsStorage


def main() -> None:
    parser = argparse.ArgumentParser(description="City News Network Pipeline")
    parser.add_argument("--config", default="config/cities.yaml", help="Path to cities.yaml")
    parser.add_argument("--city", default=None, help="Run only one city id (e.g. kazan)")
    parser.add_argument("--once", action="store_true", help="Run one cycle and exit")
    parser.add_argument("--loop", action="store_true", help="Run continuously on POLL_INTERVAL_MINUTES")
    parser.add_argument("--dry-run", action="store_true", help="Use MockRewriter instead of LLM API")
    parser.add_argument("--auto-publish", action="store_true", help="Skip moderation and publish immediately")
    parser.add_argument("--notify-tg", action="store_true", help="Send pending drafts to Telegram moderation bot after cycle")
    parser.add_argument("--list-max-chats", action="store_true", help="Query MAX POST /subscriptions to inspect chat IDs")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    base_dir = Path(__file__).resolve().parent
    settings = load_settings(base_dir=base_dir)

    if args.list_max_chats:
        pub = MaxBotPublisher(
            bot_token=settings.max_bot_token,
            api_base_url=settings.max_api_base_url,
            ca_bundle=settings.max_ca_bundle,
        )
        print(json.dumps(pub.list_subscriptions(), ensure_ascii=False, indent=2))
        return

    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = base_dir / config_path
    cities = load_cities(config_path)

    db_path = Path(settings.db_path)
    if not db_path.is_absolute():
        db_path = base_dir / db_path
    storage = NewsStorage(db_path)

    rewriter = MockRewriter() if args.dry_run else create_rewriter(settings)
    fetcher = WebFetcher()
    publishers = create_publishers(settings, base_dir=base_dir) if args.auto_publish else []

    def _run_step() -> None:
        stats, drafts = run_pipeline_cycle(
            settings=settings,
            cities=cities,
            storage=storage,
            rewriter=rewriter,
            fetcher=fetcher,
            publishers=publishers,
            auto_publish=args.auto_publish,
            city_filter=args.city,
            base_dir=base_dir,
        )
        logging.info(
            "Done: cities=%d fetched=%d drafts=%d dup=%d semantic_dup=%d kw_skip=%d irrelevant=%d errors=%d",
            stats.cities_processed,
            stats.articles_fetched,
            stats.drafts_created,
            stats.skipped_duplicate,
            stats.skipped_semantic_duplicate,
            stats.skipped_keyword,
            stats.skipped_irrelevant,
            len(stats.errors),
        )
        for d in drafts:
            logging.info("  Draft #%d [%s]: %s (img=%s)", d.id, d.city_name, d.rewritten_title, bool(d.image_path))

        if args.notify_tg and settings.tg_mod_bot_token and settings.tg_mod_chat_id:
            from aiogram import Bot

            async def _push() -> None:
                bot = Bot(token=settings.tg_mod_bot_token)
                try:
                    sent = await dispatch_unnotified_drafts(bot, settings.tg_mod_chat_id, storage)
                    logging.info("Sent %d drafts to Telegram moderation", sent)
                finally:
                    await bot.session.close()

            asyncio.run(_push())

    if args.loop:
        interval = max(60, settings.poll_interval_minutes * 60)
        while True:
            _run_step()
            logging.info("Sleeping %d seconds...", interval)
            time.sleep(interval)
    else:
        _run_step()


if __name__ == "__main__":
    main()
