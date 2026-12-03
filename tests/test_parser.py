"""Tests for RSS/Atom parsing, HTML article/image extraction, and Pillow validation."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from src.models import RawArticle, SourceConfig
from src.parser.fetcher import validate_and_save_image
from src.parser.html_extractor import enrich_article_from_html, extract_listing_articles
from src.parser.rss_parser import parse_rss_or_atom


class ParserTests(unittest.TestCase):
    def test_parse_rss_with_enclosure_and_media(self) -> None:
        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
          <channel>
            <title>Казань Новости</title>
            <item>
              <title>В центре Казани обновят набережную</title>
              <link>https://example.ru/news/101</link>
              <pubDate>Mon, 30 Nov 2026 10:00:00 +0300</pubDate>
              <description><![CDATA[<p>Краткий анонс события в Казани.</p>]]></description>
              <enclosure url="/images/embankment.jpg" type="image/jpeg" />
            </item>
            <item>
              <title>Новая станция метро в Казани</title>
              <link>https://example.ru/news/102</link>
              <description><![CDATA[<img src="/img/metro.png"/>Подробности строительства.]]></description>
            </item>
          </channel>
        </rss>
        """.encode("utf-8")

        items = parse_rss_or_atom(rss_xml, city_id="kazan", source_name="TestSite", feed_url="https://example.ru/rss")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].image_url, "https://example.ru/images/embankment.jpg")
        self.assertEqual(items[0].summary, "Краткий анонс события в Казани.")
        self.assertIsNotNone(items[0].published_at)
        self.assertEqual(items[1].image_url, "https://example.ru/img/metro.png")

    def test_parse_atom_feed(self) -> None:
        atom_xml = """<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <title>City Atom</title>
          <entry>
            <title>Открытие парка в Казани</title>
            <link rel="alternate" href="/park-open" />
            <updated>2026-11-30T11:15:00+03:00</updated>
            <summary>Большое событие выходных.</summary>
          </entry>
        </feed>
        """.encode("utf-8")

        items = parse_rss_or_atom(atom_xml, city_id="kazan", source_name="AtomSite", feed_url="https://kzn.example/feed")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].url, "https://kzn.example/park-open")

    def test_enrich_article_from_html_prefers_og_image_and_cleans_body(self) -> None:
        html_bytes = """
        <html>
          <head>
            <meta property="og:image" content="/media/cover_kazan.jpg" />
          </head>
          <body>
            <nav>Меню сайта Новости Спорт Погода</nav>
            <article>
              <h1>Заголовок</h1>
              <img src="/static/logo.png" />
              <p>Первый полноценный абзац новости о строительстве новой развязки в Казани.</p>
              <p>Работы планируют завершить к осени следующего года, движение уже частично перенаправлено.</p>
              <script>console.log("ignore me");</script>
            </article>
            <footer>Все права защищены</footer>
          </body>
        </html>
        """.encode("utf-8")

        stub = RawArticle(
            city_id="kazan",
            source_name="116.ru",
            url="https://116.ru/text/transport/12345/",
            title="В Казани строят новую развязку",
        )
        source = SourceConfig(name="116.ru", type="rss", url="https://116.ru/rss")
        enriched = enrich_article_from_html(stub, html_bytes, source)

        self.assertEqual(enriched.image_url, "https://116.ru/media/cover_kazan.jpg")
        self.assertIn("строительстве новой развязки", enriched.body)
        self.assertNotIn("Меню сайта", enriched.body)
        self.assertNotIn("console.log", enriched.body)

    def test_enrich_article_json_ld_image_fallback(self) -> None:
        html_bytes = """
        <html>
          <head>
            <script type="application/ld+json">
              {"@type": "NewsArticle", "image": {"url": "https://cdn.example/photo.jpg"}}
            </script>
          </head>
          <body><article><p>Достаточно длинный абзац текста новости города Казани.</p></article></body>
        </html>
        """.encode("utf-8")

        stub = RawArticle(city_id="kazan", source_name="Test", url="https://example.ru/1", title="Test")
        enriched = enrich_article_from_html(stub, html_bytes, SourceConfig(name="Test", url="https://example.ru"))
        self.assertEqual(enriched.image_url, "https://cdn.example/photo.jpg")

    def test_extract_listing_articles_html_mode(self) -> None:
        html_bytes = """
        <html><body>
          <div class="news-list">
            <article><h2><a href="/news/a1">В Казани запустили новый автобусный маршрут до аэропорта</a></h2></article>
            <article><h2><a href="/news/a2">Кратко</a></h2></article>
          </div>
        </body></html>
        """.encode("utf-8")

        source = SourceConfig(name="LocalSite", type="html", url="https://local.example/news")
        items = extract_listing_articles(html_bytes, city_id="kazan", source=source)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].url, "https://local.example/news/a1")

    def test_extract_listing_articles_with_self_link_xpath(self) -> None:
        html_bytes = """
        <html><body>
          <a href="/news/411"><strong>Важная новость Казани</strong> Краткий лид</a>
        </body></html>
        """.encode("utf-8")
        source = SourceConfig(
            name="RV",
            type="html",
            url="https://rv.example/news",
            item_xpath="//a[starts-with(@href, '/news/') and .//strong]",
            title_xpath=".//strong",
            link_xpath=".",
        )
        items = extract_listing_articles(html_bytes, city_id="kazan", source=source)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "Важная новость Казани")
        self.assertEqual(items[0].url, "https://rv.example/news/411")

    def test_enrich_article_cp1251_charset(self) -> None:
        html_bytes = (
            '<html><head><meta http-equiv="Content-Type" content="text/html; charset=windows-1251"></head>'
            "<body><article><p>В Казани открылась новая выставка современного искусства.</p></article></body></html>"
        ).encode("cp1251")
        stub = RawArticle(city_id="kazan", source_name="OldSite", url="https://old.example/1", title="Выставка")
        enriched = enrich_article_from_html(stub, html_bytes, SourceConfig(name="OldSite", url="https://old.example"))
        self.assertIn("выставка современного искусства", enriched.body)

    def test_validate_and_save_image_dimensions_and_conversion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)

            # Too small thumbnail should be rejected
            small_buf = io.BytesIO()
            Image.new("RGB", (150, 150), color=(255, 0, 0)).save(small_buf, format="PNG")
            self.assertIsNone(
                validate_and_save_image(small_buf.getvalue(), "https://ex/small.png", out_dir, 400, 250)
            )

            # Valid RGBA PNG should be converted to JPEG
            good_buf = io.BytesIO()
            Image.new("RGBA", (800, 500), color=(10, 120, 200, 180)).save(good_buf, format="PNG")
            saved = validate_and_save_image(good_buf.getvalue(), "https://ex/good.png", out_dir, 400, 250)
            self.assertIsNotNone(saved)
            assert saved is not None
            self.assertTrue(saved.exists())
            self.assertEqual(saved.suffix, ".jpg")
            with Image.open(saved) as check_img:
                self.assertEqual(check_img.format, "JPEG")
                self.assertEqual(check_img.size, (800, 500))


if __name__ == "__main__":
    unittest.main()
