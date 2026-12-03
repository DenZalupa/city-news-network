"""Tests for LocalExportPublisher, TelegramBridgePublisher, and MaxBotPublisher."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from src.models import CityConfig, DraftRecord
from src.publishers.local_export import LocalExportPublisher
from src.publishers.max_bot import MaxBotPublisher, extract_upload_token
from src.publishers.telegram_channel import TelegramBridgePublisher


class PublishersTests(unittest.TestCase):
    def _sample_draft(self, image_path: str | None = None, body: str = "Короткий текст новости.") -> DraftRecord:
        return DraftRecord(
            id=7,
            city_id="kazan",
            city_name="Казань",
            source_name="116.ru",
            source_url="https://116.ru/news/7",
            original_title="Оригинал",
            original_body="Оригинальный текст",
            rewritten_title="В Казани открыли сквер",
            rewritten_body=body,
            hashtags=["#Казань"],
            image_path=image_path,
        )

    def test_local_export_publisher(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            img_path = root / "sample.jpg"
            Image.new("RGB", (500, 300), color=(30, 80, 120)).save(img_path, format="JPEG")

            pub = LocalExportPublisher(export_dir=root / "ready")
            city = CityConfig(id="kazan", name="Казань")
            draft = self._sample_draft(image_path=str(img_path))
            result = pub.publish(draft, city)

            self.assertTrue(result.success)
            bundle = Path(result.destination)
            self.assertTrue((bundle / "post.txt").exists())
            self.assertTrue((bundle / "image.jpg").exists())
            self.assertTrue((root / "ready" / "preview.html").exists())
            preview_html = (root / "ready" / "preview.html").read_text(encoding="utf-8")
            self.assertIn("В Казани открыли сквер", preview_html)
            meta = json.loads((bundle / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["city_id"], "kazan")

    def test_extract_upload_token_variants(self) -> None:
        self.assertEqual(extract_upload_token({"token": "abc"}), "abc")
        self.assertEqual(
            extract_upload_token({"photos": {"p123": {"token": "nested-tok"}}}),
            "nested-tok",
        )

    @patch("src.publishers.max_bot.time.sleep")
    @patch("src.publishers.max_bot.requests.post")
    def test_max_bot_two_step_upload_and_retry(self, mock_post: MagicMock, _mock_sleep: MagicMock) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "photo.jpg"
            Image.new("RGB", (600, 400), color=(0, 128, 0)).save(img_path, format="JPEG")

            init_upload = MagicMock(status_code=200)
            init_upload.json.return_value = {"url": "https://iu.oneme.ru/uploadImage?photoIds=1"}

            cdn_upload = MagicMock(status_code=200)
            cdn_upload.json.return_value = {"photos": {"1": {"token": "media_tok_99"}}}

            not_ready = MagicMock(status_code=400, text='{"code": "attachment.not.ready"}')

            send_ok = MagicMock(status_code=200)
            send_ok.json.return_value = {"message": {"body": {"mid": "msg-555"}}}

            mock_post.side_effect = [init_upload, cdn_upload, not_ready, send_ok]

            pub = MaxBotPublisher(bot_token="max_secret_token", min_interval_sec=0.0)
            city = CityConfig(id="kazan", name="Казань", max_chat_id="-100777")
            result = pub.publish(self._sample_draft(image_path=str(img_path)), city)

            self.assertTrue(result.success)
            self.assertEqual(result.external_id, "msg-555")

            # Check raw Authorization header (no 'Bearer ') and final attachment token payload
            final_call = mock_post.call_args_list[-1]
            self.assertEqual(final_call.kwargs["headers"]["Authorization"], "max_secret_token")
            self.assertEqual(final_call.kwargs["params"], {"chat_id": "-100777"})
            self.assertEqual(
                final_call.kwargs["json"]["attachments"],
                [{"type": "image", "payload": {"token": "media_tok_99"}}],
            )

    @patch("src.publishers.max_bot.requests.post")
    def test_max_bot_list_subscriptions(self, mock_post: MagicMock) -> None:
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"subscriptions": [{"chat_id": -1001, "title": "Казань"}]}
        mock_post.return_value = resp

        pub = MaxBotPublisher(bot_token="tok")
        data = pub.list_subscriptions()
        self.assertEqual(data["subscriptions"][0]["chat_id"], -1001)
        self.assertTrue(mock_post.call_args.args[0].endswith("/subscriptions"))

    @patch("src.publishers.telegram_channel.requests.post")
    def test_telegram_bridge_splits_long_caption(self, mock_post: MagicMock) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "photo.jpg"
            Image.new("RGB", (600, 400), color=(20, 20, 20)).save(img_path, format="JPEG")

            ok_resp = MagicMock(status_code=200)
            ok_resp.json.return_value = {"ok": True, "result": {"message_id": 88}}
            mock_post.return_value = ok_resp

            pub = TelegramBridgePublisher(bot_token="123:abc")
            city = CityConfig(id="kazan", name="Казань", telegram_bridge_chat_id="@kazan_bridge")
            long_draft = self._sample_draft(image_path=str(img_path), body="А" * 1100)
            result = pub.publish(long_draft, city)

            self.assertTrue(result.success)
            self.assertEqual(mock_post.call_count, 2)
            self.assertTrue(mock_post.call_args_list[0].args[0].endswith("/sendPhoto"))
            self.assertTrue(mock_post.call_args_list[1].args[0].endswith("/sendMessage"))


if __name__ == "__main__":
    unittest.main()
