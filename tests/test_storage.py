"""Tests for SQLite URL/headline deduplication and draft storage."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src.models import DraftStatus, RawArticle, RewrittenPost
from src.storage import NewsStorage, canonicalize_url


class StorageTests(unittest.TestCase):
    def test_canonicalize_url_strips_tracking(self) -> None:
        a = canonicalize_url("https://116.ru/text/gorod/123/?utm_source=tg&yclid=999#comments")
        b = canonicalize_url("https://116.ru/text/gorod/123")
        self.assertEqual(a, b)

    def test_dedup_cross_outlet_similar_headlines_and_allows_distinct(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = NewsStorage(Path(tmp) / "test.db")
            first = RawArticle(
                city_id="kazan",
                source_name="116.ru",
                url="https://116.ru/text/1",
                title="В Казани на сутки перекроют улицу Баумана из-за ремонта сетей",
            )
            storage.mark_seen(first, outcome="drafted")

            # Same URL with tracking param -> duplicate
            is_dup_url, _ = storage.is_duplicate(
                city_id="kazan",
                url="https://116.ru/text/1/?utm_source=rss",
                title="Другой заголовок",
                city_name="Казань",
            )
            self.assertTrue(is_dup_url)

            # Different site, same Kazan news event -> duplicate via title similarity
            is_dup_title, reason = storage.is_duplicate(
                city_id="kazan",
                url="https://tatar-inform.ru/news/555",
                title="Улицу Баумана в Казани перекрыли из-за ремонта сетей",
                city_name="Казань",
                title_threshold=0.55,
            )
            self.assertTrue(is_dup_title, msg=f"Expected duplicate headline, got {reason}")

            # Completely different Kazan news -> NOT duplicate
            is_dup_other, _ = storage.is_duplicate(
                city_id="kazan",
                url="https://business-gazeta.ru/news/777",
                title="В Казани открыли новую ледовую арену на 5000 зрителей",
                city_name="Казань",
                title_threshold=0.55,
            )
            self.assertFalse(is_dup_other)

    def test_draft_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = NewsStorage(Path(tmp) / "test.db")
            article = RawArticle(
                city_id="kazan",
                source_name="KazanFirst",
                url="https://kazanfirst.ru/news/1",
                title="Оригинал",
                body="Текст оригинала",
            )
            rewritten = RewrittenPost(
                is_relevant=True,
                title="Новый заголовок",
                body="Переписанный текст",
                hashtags=["#Казань"],
            )
            draft = storage.create_draft(article, "Казань", rewritten, image_path=None)
            self.assertEqual(draft.status, DraftStatus.PENDING)

            storage.set_moderation_message_id(draft.id, 4242)
            updated = storage.set_draft_status(draft.id, DraftStatus.PUBLISHED)
            assert updated is not None
            self.assertEqual(updated.status, DraftStatus.PUBLISHED)
            self.assertEqual(updated.moderation_message_id, 4242)

    def test_get_recent_draft_titles_excludes_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = NewsStorage(Path(tmp) / "test.db")
            a1 = RawArticle(city_id="kazan", source_name="S1", url="https://s1/1", title="Оригинал 1")
            a2 = RawArticle(city_id="kazan", source_name="S2", url="https://s2/2", title="Спам 2")
            storage.create_draft(
                a1,
                "Казань",
                RewrittenPost(title="Минниханов подписал закон", body="Текст"),
                image_path=None,
                status=DraftStatus.PUBLISHED,
            )
            storage.create_draft(
                a2,
                "Казань",
                RewrittenPost(title="Отклонённый пост", body="Текст"),
                image_path=None,
                status=DraftStatus.REJECTED,
            )

            titles = storage.get_recent_draft_titles("kazan", hours=48, limit=15)
            self.assertEqual(len(titles), 1)
            self.assertIn("Минниханов подписал закон", titles[0])


if __name__ == "__main__":
    unittest.main()
