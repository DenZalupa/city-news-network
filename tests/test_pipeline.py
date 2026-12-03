"""End-to-end integration test for the multi-city pipeline with mocked network & LLM."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from src.config_loader import load_cities
from src.models import AppSettings, CityConfig, DraftStatus, RawArticle, RewrittenPost, SourceConfig
from src.moderation.telegram_bot import (
    build_moderation_keyboard,
    format_moderation_text,
    publish_draft_to_targets,
)
from src.pipeline import run_pipeline_cycle
from src.publishers.local_export import LocalExportPublisher
from src.rewriter.base import BaseRewriter
from src.storage import NewsStorage


class _FakeFetcher:
    def __init__(self, responses: dict[str, bytes], img_bytes: bytes) -> None:
        self.responses = responses
        self.img_bytes = img_bytes

    def fetch_bytes(self, url: str, use_browser: bool = False) -> bytes:
        if url not in self.responses:
            raise KeyError(f"Unexpected URL in test: {url}")
        return self.responses[url]

    def download_and_prepare_image(
        self,
        image_url: str,
        output_dir: Path,
        min_width: int = 400,
        min_height: int = 250,
        referer: str | None = None,
    ) -> Path | None:
        from src.parser.fetcher import validate_and_save_image

        return validate_and_save_image(
            image_bytes=self.img_bytes,
            image_key=image_url,
            output_dir=output_dir,
            min_width=min_width,
            min_height=min_height,
        )


class _SelectiveRewriter(BaseRewriter):
    def rewrite(
        self,
        article: RawArticle,
        city: CityConfig,
        variation_hint: str = "",
        recent_titles: list[str] | None = None,
    ) -> RewrittenPost:
        if "Москве" in article.title:
            return RewrittenPost(is_relevant=False, rejection_reason="Другой город")
        if recent_titles and "застройщики" in article.title.lower() and any("непроданные" in t.lower() for t in recent_titles):
            return RewrittenPost(
                is_relevant=True,
                is_duplicate=True,
                duplicate_of=recent_titles[0],
            )
        return RewrittenPost(
            is_relevant=True,
            title=f"{city.name}: {article.title}",
            body=f"Краткий пересказ новости ({article.source_name}): {article.body[:120]}",
            hashtags=list(city.hashtags),
        )


class PipelineIntegrationTests(unittest.TestCase):
    def test_cities_yaml_loads_kazan_enabled(self) -> None:
        config_path = Path(__file__).resolve().parent.parent / "config" / "cities.yaml"
        cities = load_cities(config_path)
        kazan = [c for c in cities if c.id == "kazan"]
        self.assertEqual(len(kazan), 1)
        self.assertTrue(kazan[0].enabled)
        self.assertGreaterEqual(len(kazan[0].sources), 3)

    def test_end_to_end_pipeline_filters_dedups_and_exports(self) -> None:
        img_buf = io.BytesIO()
        Image.new("RGB", (640, 420), color=(40, 100, 160)).save(img_buf, format="JPEG")

        rss_a = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>В Казани открыли новый мост через Кабан</title>
            <link>https://site-a.ru/news/1</link>
          </item>
          <item>
            <title>Срочно: erid:2Vtz рекламная акция</title>
            <link>https://site-a.ru/news/ad</link>
          </item>
          <item>
            <title>В Москве прошёл форум дизайна</title>
            <link>https://site-a.ru/news/moscow</link>
          </item>
        </channel></rss>""".encode("utf-8")

        rss_b = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>Новый мост через Кабан открыли в Казани</title>
            <link>https://site-b.ru/post/99</link>
          </item>
        </channel></rss>""".encode("utf-8")

        article_html = """<html><head><meta property="og:image" content="https://cdn.site-a.ru/bridge.jpg"/></head>
        <body><article><p>Сегодня в Казани торжественно открыли пешеходный мост через озеро Кабан.</p></article></body></html>""".encode("utf-8")

        moscow_html = """<html><body><article><p>В Москве открылся крупный форум промышленного дизайна.</p></article></body></html>""".encode("utf-8")

        fetcher = _FakeFetcher(
            responses={
                "https://site-a.ru/rss": rss_a,
                "https://site-b.ru/rss": rss_b,
                "https://site-a.ru/news/1": article_html,
                "https://site-a.ru/news/moscow": moscow_html,
            },
            img_bytes=img_buf.getvalue(),
        )

        city = CityConfig(
            id="kazan",
            name="Казань",
            enabled=True,
            keywords_exclude=["erid:"],
            hashtags=["#Казань"],
            sources=[
                SourceConfig(name="SiteA", type="rss", url="https://site-a.ru/rss"),
                SourceConfig(name="SiteB", type="rss", url="https://site-b.ru/rss"),
            ],
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = AppSettings(
                llm_provider="mock",
                db_path=str(root / "news.db"),
                media_dir=str(root / "media"),
                export_dir=str(root / "ready"),
                dedup_title_threshold=0.55,
            )
            storage = NewsStorage(Path(settings.db_path))
            publisher = LocalExportPublisher(export_dir=Path(settings.export_dir))

            stats, drafts = run_pipeline_cycle(
                settings=settings,
                cities=[city],
                storage=storage,
                rewriter=_SelectiveRewriter(),
                fetcher=fetcher,  # type: ignore[arg-type]
                publishers=[publisher],
                auto_publish=True,
                base_dir=root,
            )

            self.assertEqual(stats.cities_processed, 1)
            self.assertEqual(stats.skipped_keyword, 1)
            self.assertEqual(stats.skipped_irrelevant, 1)
            self.assertEqual(stats.skipped_duplicate, 1)
            self.assertEqual(stats.drafts_created, 1)
            self.assertEqual(stats.published_directly, 1)
            self.assertEqual(len(drafts), 1)
            self.assertIsNotNone(drafts[0].image_path)
            assert drafts[0].image_path is not None
            self.assertTrue(Path(drafts[0].image_path).exists())

    def test_moderation_formatting_and_approval_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage = NewsStorage(root / "news.db")
            city = CityConfig(id="kazan", name="Казань", hashtags=["#Казань"])
            article = RawArticle(
                city_id="kazan",
                source_name="116.ru",
                url="https://116.ru/news/55",
                title="Праздник в Казани",
                body="Подробности мероприятия.",
            )
            draft = storage.create_draft(
                article=article,
                city_name=city.name,
                rewritten=RewrittenPost(
                    is_relevant=True,
                    title="В Казани пройдёт городской фестиваль",
                    body="Мероприятие состоится в эти выходные на набережной Казанки.",
                    hashtags=["#Казань"],
                ),
                image_path=None,
                status=DraftStatus.PENDING,
            )

            kb = build_moderation_keyboard(draft.id)
            self.assertEqual(len(kb.inline_keyboard), 2)
            preview = format_moderation_text(draft)
            self.assertIn("Казань", preview)
            self.assertIn("городской фестиваль", preview)

            pub = LocalExportPublisher(export_dir=root / "ready")
            results = publish_draft_to_targets(draft, city, [pub], storage)
            self.assertEqual(len(results), 1)
            self.assertTrue(results[0].success)
            updated = storage.get_draft(draft.id)
            assert updated is not None
            self.assertEqual(updated.status, DraftStatus.PUBLISHED)

    def test_pipeline_falls_back_to_large_article_image_when_thumb_too_small(self) -> None:
        small_buf = io.BytesIO()
        Image.new("RGB", (135, 135), color=(100, 100, 100)).save(small_buf, format="PNG")
        large_buf = io.BytesIO()
        Image.new("RGB", (800, 500), color=(20, 150, 90)).save(large_buf, format="JPEG")

        class _MultiImgFetcher(_FakeFetcher):
            def download_and_prepare_image(
                self,
                image_url: str,
                output_dir: Path,
                min_width: int = 400,
                min_height: int = 250,
                referer: str | None = None,
            ) -> Path | None:
                from src.parser.fetcher import validate_and_save_image

                raw = small_buf.getvalue() if "thumb" in image_url else large_buf.getvalue()
                return validate_and_save_image(raw, image_url, output_dir, min_width, min_height)

        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><item>
          <title>Новость Казани с мелкой заглушкой в RSS</title>
          <link>https://bg.example/news/1</link>
        </item></channel></rss>""".encode("utf-8")

        html_page = """<html>
          <head><script type="application/ld+json">{"image": "https://bg.example/thumb.png"}</script></head>
          <body><article><img src="https://bg.example/hero.jpg"/><p>Подробности события в Казани.</p></article></body>
        </html>""".encode("utf-8")

        fetcher = _MultiImgFetcher(
            responses={"https://bg.example/rss": rss_xml, "https://bg.example/news/1": html_page},
            img_bytes=large_buf.getvalue(),
        )
        city = CityConfig(
            id="kazan",
            name="Казань",
            sources=[SourceConfig(name="BG", type="rss", url="https://bg.example/rss")],
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = AppSettings(llm_provider="mock", db_path=str(root / "db.sqlite"), media_dir=str(root / "m"))
            storage = NewsStorage(Path(settings.db_path))
            stats, drafts = run_pipeline_cycle(
                settings=settings,
                cities=[city],
                storage=storage,
                rewriter=_SelectiveRewriter(),
                fetcher=fetcher,  # type: ignore[arg-type]
                base_dir=root,
            )
            self.assertEqual(stats.drafts_created, 1)
            self.assertEqual(drafts[0].image_url, "https://bg.example/hero.jpg")
            self.assertIsNotNone(drafts[0].image_path)

    def test_pipeline_semantic_dedup_across_distinct_headlines(self) -> None:
        img_buf = io.BytesIO()
        Image.new("RGB", (600, 400), color=(10, 90, 140)).save(img_buf, format="JPEG")

        rss_a = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><item>
          <title>Минниханов подписал закон о налоге на непроданные квартиры</title>
          <link>https://a.example/1</link>
        </item></channel></rss>""".encode("utf-8")

        rss_b = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><item>
          <title>Застройщики в Татарстане будут платить новый сбор с 2027 года</title>
          <link>https://b.example/2</link>
        </item></channel></rss>""".encode("utf-8")

        html_ok = "<html><body><article><p>Подробности регионального закона.</p></article></body></html>".encode("utf-8")
        fetcher = _FakeFetcher(
            responses={
                "https://a.example/rss": rss_a,
                "https://b.example/rss": rss_b,
                "https://a.example/1": html_ok,
                "https://b.example/2": html_ok,
            },
            img_bytes=img_buf.getvalue(),
        )
        city = CityConfig(
            id="kazan",
            name="Казань",
            sources=[
                SourceConfig(name="SiteA", type="rss", url="https://a.example/rss"),
                SourceConfig(name="SiteB", type="rss", url="https://b.example/rss"),
            ],
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = AppSettings(llm_provider="mock", db_path=str(root / "db.sqlite"), media_dir=str(root / "m"))
            storage = NewsStorage(Path(settings.db_path))
            stats, drafts = run_pipeline_cycle(
                settings=settings,
                cities=[city],
                storage=storage,
                rewriter=_SelectiveRewriter(),
                fetcher=fetcher,  # type: ignore[arg-type]
                base_dir=root,
            )
            self.assertEqual(stats.drafts_created, 1)
            self.assertEqual(stats.skipped_semantic_duplicate, 1)
            self.assertEqual(len(drafts), 1)


if __name__ == "__main__":
    unittest.main()
