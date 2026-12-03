"""Telegram channel bridge publisher for crossposting into MAX via SMM services/bots."""

from __future__ import annotations

import requests

from src.models import CityConfig, DraftRecord
from src.publishers.base import BasePublisher, PublishResult


class TelegramBridgePublisher(BasePublisher):
    """Publishes approved posts to a Telegram channel connected to a MAX crossposter."""

    name = "telegram_bridge"

    def __init__(self, bot_token: str, timeout: int = 25) -> None:
        if not bot_token:
            raise ValueError("TG_BRIDGE_BOT_TOKEN is required for TelegramBridgePublisher")
        self.bot_token = bot_token
        self.timeout = timeout
        self.api_base = f"https://api.telegram.org/bot{bot_token}"

    def publish(self, draft: DraftRecord, city: CityConfig) -> PublishResult:
        chat_id = city.telegram_bridge_chat_id.strip()
        if not chat_id:
            return PublishResult(
                publisher=self.name,
                success=False,
                destination="",
                details=f"telegram_bridge_chat_id is empty for city '{city.id}'",
            )

        text = draft.to_rewritten_post().format_text()
        image_path = draft.image_path

        if image_path:
            if len(text) <= 1024:
                with open(image_path, "rb") as img_f:
                    resp = requests.post(
                        f"{self.api_base}/sendPhoto",
                        data={"chat_id": chat_id, "caption": text},
                        files={"photo": img_f},
                        timeout=self.timeout,
                    )
            else:
                # Send photo first, then full text if caption exceeds Telegram's 1024-char limit
                with open(image_path, "rb") as img_f:
                    photo_resp = requests.post(
                        f"{self.api_base}/sendPhoto",
                        data={"chat_id": chat_id},
                        files={"photo": img_f},
                        timeout=self.timeout,
                    )
                photo_resp.raise_for_status()
                resp = requests.post(
                    f"{self.api_base}/sendMessage",
                    json={"chat_id": chat_id, "text": text},
                    timeout=self.timeout,
                )
        else:
            resp = requests.post(
                f"{self.api_base}/sendMessage",
                json={"chat_id": chat_id, "text": text},
                timeout=self.timeout,
            )

        resp.raise_for_status()
        payload = resp.json()
        msg_id = str(payload.get("result", {}).get("message_id", ""))
        return PublishResult(
            publisher=self.name,
            success=bool(payload.get("ok", True)),
            destination=chat_id,
            external_id=msg_id,
            details="Published to Telegram bridge channel",
        )
