"""Official MAX Messenger Bot API publisher (platform-api2.max.ru)."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Optional, Union

import requests

from src.models import CityConfig, DraftRecord
from src.publishers.base import BasePublisher, PublishResult

logger = logging.getLogger(__name__)


def extract_upload_token(payload: dict[str, Any]) -> Optional[str]:
    """Extract media token from MAX upload endpoint responses."""
    direct = payload.get("token")
    if isinstance(direct, str) and direct:
        return direct

    photos = payload.get("photos")
    if isinstance(photos, dict):
        for entry in photos.values():
            if isinstance(entry, dict) and isinstance(entry.get("token"), str):
                return entry["token"]
    return None


class MaxBotPublisher(BasePublisher):
    """Publishes text and images to MAX Messenger channels via Bot API."""

    name = "max_bot"

    def __init__(
        self,
        bot_token: str,
        api_base_url: str = "https://platform-api2.max.ru",
        ca_bundle: str = "",
        timeout: int = 30,
        min_interval_sec: float = 0.6,
    ) -> None:
        if not bot_token:
            raise ValueError("MAX_BOT_TOKEN is required for MaxBotPublisher")
        self.bot_token = bot_token
        self.api_base_url = api_base_url.rstrip("/")
        self.verify: Union[bool, str] = ca_bundle.strip() if ca_bundle.strip() else True
        self.timeout = timeout
        self.min_interval_sec = min_interval_sec
        self._last_sent_per_chat: dict[str, float] = {}

    def _headers(self, json_body: bool = True) -> dict[str, str]:
        # MAX Bot API requires raw access_token in Authorization header (without 'Bearer ')
        headers = {
            "Authorization": self.bot_token,
            "Accept": "application/json",
        }
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    def _respect_rate_limit(self, chat_id: str) -> None:
        now = time.monotonic()
        prev = self._last_sent_per_chat.get(chat_id, 0.0)
        wait = self.min_interval_sec - (now - prev)
        if wait > 0:
            time.sleep(wait)
        self._last_sent_per_chat[chat_id] = time.monotonic()

    def list_subscriptions(self) -> dict[str, Any]:
        """Fetch channels/chats accessible to this MAX bot via POST /subscriptions."""
        resp = requests.post(
            f"{self.api_base_url}/subscriptions",
            headers=self._headers(json_body=True),
            json={},
            timeout=self.timeout,
            verify=self.verify,
        )
        resp.raise_for_status()
        return resp.json()

    def upload_image(self, image_path: Path) -> str:
        """Perform 2-step MAX media upload (POST /uploads?type=image -> multipart upload)."""
        init_resp = requests.post(
            f"{self.api_base_url}/uploads",
            params={"type": "image"},
            headers=self._headers(json_body=False),
            timeout=self.timeout,
            verify=self.verify,
        )
        init_resp.raise_for_status()
        init_data = init_resp.json()

        token = extract_upload_token(init_data)
        upload_url = init_data.get("url")
        if not upload_url:
            if token:
                return token
            raise RuntimeError(f"MAX /uploads did not return upload url: {init_data}")

        with open(image_path, "rb") as img_file:
            upload_resp = requests.post(
                upload_url,
                headers={"Authorization": self.bot_token},
                files={"data": (image_path.name, img_file, "image/jpeg")},
                timeout=self.timeout,
                verify=self.verify,
            )
        upload_resp.raise_for_status()
        upload_data = upload_resp.json()
        token = extract_upload_token(upload_data) or token
        if not token:
            raise RuntimeError(f"MAX upload response missing media token: {upload_data}")
        return token

    def build_message_payload(
        self,
        text: str,
        image_token: Optional[str] = None,
        image_url: Optional[str] = None,
    ) -> dict[str, Any]:
        attachments: list[dict[str, Any]] = []
        if image_token:
            attachments.append({"type": "image", "payload": {"token": image_token}})
        elif image_url:
            attachments.append({"type": "image", "payload": {"url": image_url}})

        payload: dict[str, Any] = {"text": text}
        if attachments:
            payload["attachments"] = attachments
        return payload

    def publish(self, draft: DraftRecord, city: CityConfig) -> PublishResult:
        chat_id = city.max_chat_id.strip()
        if not chat_id:
            return PublishResult(
                publisher=self.name,
                success=False,
                destination="",
                details=f"max_chat_id is empty for city '{city.id}'",
            )

        image_token: Optional[str] = None
        fallback_url: Optional[str] = None
        if draft.image_path and Path(draft.image_path).exists():
            image_token = self.upload_image(Path(draft.image_path))
        elif draft.image_url:
            fallback_url = draft.image_url

        text = draft.to_rewritten_post().format_text()
        payload = self.build_message_payload(
            text=text,
            image_token=image_token,
            image_url=fallback_url,
        )

        # Retry briefly if MAX returns attachment.not.ready or 429 rate limit
        last_error = ""
        for attempt in range(4):
            self._respect_rate_limit(chat_id)
            resp = requests.post(
                f"{self.api_base_url}/messages",
                params={"chat_id": chat_id},
                headers=self._headers(json_body=True),
                json=payload,
                timeout=self.timeout,
                verify=self.verify,
            )
            if resp.status_code < 300:
                data = resp.json()
                msg_id = str(data.get("message", {}).get("body", {}).get("mid", ""))
                return PublishResult(
                    publisher=self.name,
                    success=True,
                    destination=chat_id,
                    external_id=msg_id,
                    details="Published to MAX channel",
                )

            body_text = resp.text
            last_error = f"HTTP {resp.status_code}: {body_text}"
            if resp.status_code == 429 or "attachment.not.ready" in body_text:
                delay = 1.0 * (attempt + 1)
                logger.info("MAX API retry %d in %.1fs (%s)", attempt + 1, delay, last_error)
                time.sleep(delay)
                continue
            resp.raise_for_status()

        return PublishResult(
            publisher=self.name,
            success=False,
            destination=chat_id,
            details=last_error,
        )
