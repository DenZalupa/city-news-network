"""Tests for prompt parsing, YandexGPT, and GigaChat rewriter clients."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from src.models import CityConfig, RawArticle
from src.rewriter.base import build_prompts, parse_rewriter_json
from src.rewriter.gigachat import GigaChatRewriter
from src.rewriter.yandex_gpt import YandexGPTRewriter


class RewriterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.city = CityConfig(id="kazan", name="Казань", region="Татарстан", hashtags=["#Казань"])
        self.article = RawArticle(
            city_id="kazan",
            source_name="116.ru",
            url="https://116.ru/news/1",
            title="В Казани обновили трамваи",
            body="На маршрут №5 вышли три новых трамвая.",
        )

    def test_parse_rewriter_json_with_fences_and_rejection(self) -> None:
        raw = """Вот результат:
        ```json
        {
          "is_relevant": false,
          "rejection_reason": "Федеральная новость без привязки к Казани",
          "title": "",
          "body": "",
          "hashtags": []
        }
        ```"""
        parsed = parse_rewriter_json(raw, default_hashtags=["#Казань"])
        self.assertFalse(parsed.is_relevant)
        self.assertIn("Федеральная", parsed.rejection_reason)

    def test_parse_rewriter_json_semantic_duplicate_and_prompt_includes_recent(self) -> None:
        _, user_prompt = build_prompts(
            self.article,
            self.city,
            recent_titles=["Минниханов подписал закон о налоге на непроданные квартиры"],
        )
        self.assertIn("1. Минниханов подписал закон", user_prompt)

        raw = '{"is_relevant": true, "is_duplicate": true, "duplicate_of": "Минниханов подписал закон"}'
        parsed = parse_rewriter_json(raw, default_hashtags=["#Казань"])
        self.assertTrue(parsed.is_duplicate)
        self.assertIn("Минниханов", parsed.duplicate_of)

    @patch("src.rewriter.yandex_gpt.requests.post")
    def test_yandex_gpt_rewriter_request_and_response(self, mock_post: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "result": {
                "alternatives": [
                    {
                        "message": {
                            "text": '{"is_relevant": true, "title": "Новые трамваи в Казани", "body": "На пятый маршрут вышли три состава.", "hashtags": ["#Казань"]}'
                        }
                    }
                ]
            }
        }
        mock_post.return_value = mock_resp

        rewriter = YandexGPTRewriter(folder_id="fld123", api_key="secret-key", model="yandexgpt-lite")
        result = rewriter.rewrite(self.article, self.city)

        self.assertTrue(result.is_relevant)
        self.assertEqual(result.title, "Новые трамваи в Казани")
        call_kwargs = mock_post.call_args.kwargs
        self.assertEqual(call_kwargs["headers"]["Authorization"], "Api-Key secret-key")
        self.assertEqual(call_kwargs["json"]["modelUri"], "gpt://fld123/yandexgpt-lite")

    @patch("src.rewriter.gigachat.requests.post")
    def test_gigachat_rewriter_caches_oauth_and_retries_401(self, mock_post: MagicMock) -> None:
        oauth_resp = MagicMock()
        oauth_resp.status_code = 200
        oauth_resp.json.return_value = {"access_token": "tok-1"}

        chat_ok = MagicMock()
        chat_ok.status_code = 200
        chat_ok.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": '{"is_relevant": true, "title": "Трамваи на маршруте 5", "body": "Обновление транспорта в Казани.", "hashtags": ["#Казань"]}'
                    }
                }
            ]
        }

        chat_401 = MagicMock()
        chat_401.status_code = 401

        oauth_resp_2 = MagicMock()
        oauth_resp_2.status_code = 200
        oauth_resp_2.json.return_value = {"access_token": "tok-2"}

        mock_post.side_effect = [oauth_resp, chat_ok, chat_401, oauth_resp_2, chat_ok]

        rewriter = GigaChatRewriter(credentials="base64creds", verify_ssl=False)
        first = rewriter.rewrite(self.article, self.city)
        second = rewriter.rewrite(self.article, self.city)

        self.assertEqual(first.title, "Трамваи на маршруте 5")
        self.assertEqual(second.title, "Трамваи на маршруте 5")
        self.assertEqual(mock_post.call_count, 5)


if __name__ == "__main__":
    unittest.main()
