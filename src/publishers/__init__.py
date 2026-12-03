"""Publisher factory for multi-target post delivery."""

from __future__ import annotations

from pathlib import Path

from src.models import AppSettings
from src.publishers.base import BasePublisher
from src.publishers.local_export import LocalExportPublisher
from src.publishers.max_bot import MaxBotPublisher
from src.publishers.telegram_channel import TelegramBridgePublisher


def create_publishers(settings: AppSettings, base_dir: Path | None = None) -> list[BasePublisher]:
    """Instantiate all enabled publishers from settings."""
    root = base_dir or Path.cwd()
    instances: list[BasePublisher] = []

    for name in settings.publishers:
        key = name.strip().lower()
        if key == "local_export":
            export_path = Path(settings.export_dir)
            if not export_path.is_absolute():
                export_path = root / export_path
            instances.append(LocalExportPublisher(export_dir=export_path))
        elif key == "telegram_bridge":
            instances.append(TelegramBridgePublisher(bot_token=settings.tg_bridge_bot_token))
        elif key == "max_bot":
            instances.append(
                MaxBotPublisher(
                    bot_token=settings.max_bot_token,
                    api_base_url=settings.max_api_base_url,
                    ca_bundle=settings.max_ca_bundle,
                )
            )
        else:
            raise ValueError(f"Unknown publisher '{name}' in PUBLISHERS setting")
    return instances
