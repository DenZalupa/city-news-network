"""Load environment (.env) and multi-city YAML configuration."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import yaml

from src.models import AppSettings, CityConfig


def load_dotenv_file(env_path: Path) -> None:
    """Minimal .env parser without extra external dependencies."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def load_settings(base_dir: Optional[Path] = None, env_file: Optional[Path] = None) -> AppSettings:
    """Load AppSettings from environment variables and optional .env file."""
    root = base_dir or Path.cwd()
    load_dotenv_file(env_file or (root / ".env"))

    def _get(name: str, default: str = "") -> str:
        return os.environ.get(name, default).strip()

    publishers_raw = _get("PUBLISHERS", "local_export")
    publishers = [p.strip() for p in publishers_raw.split(",") if p.strip()] or ["local_export"]

    return AppSettings(
        llm_provider=_get("LLM_PROVIDER", "yandex").lower(),  # type: ignore[arg-type]
        yandex_folder_id=_get("YANDEX_FOLDER_ID"),
        yandex_api_key=_get("YANDEX_API_KEY"),
        yandex_iam_token=_get("YANDEX_IAM_TOKEN"),
        yandex_model=_get("YANDEX_MODEL", "yandexgpt-lite"),
        gigachat_credentials=_get("GIGACHAT_CREDENTIALS"),
        gigachat_scope=_get("GIGACHAT_SCOPE", "GIGACHAT_API_PERS"),
        gigachat_model=_get("GIGACHAT_MODEL", "GigaChat-2"),
        gigachat_verify_ssl=_get("GIGACHAT_VERIFY_SSL", "false"),
        tg_mod_bot_token=_get("TG_MOD_BOT_TOKEN"),
        tg_mod_chat_id=_get("TG_MOD_CHAT_ID"),
        tg_bridge_bot_token=_get("TG_BRIDGE_BOT_TOKEN"),
        publishers=publishers,
        export_dir=_get("EXPORT_DIR", "ready_posts"),
        max_bot_token=_get("MAX_BOT_TOKEN"),
        max_api_base_url=_get("MAX_API_BASE_URL", "https://platform-api2.max.ru").rstrip("/"),
        max_ca_bundle=_get("MAX_CA_BUNDLE"),
        db_path=_get("DB_PATH", "data/news_network.db"),
        media_dir=_get("MEDIA_DIR", "data/media"),
        poll_interval_minutes=int(_get("POLL_INTERVAL_MINUTES", "15")),
        min_image_width=int(_get("MIN_IMAGE_WIDTH", "400")),
        min_image_height=int(_get("MIN_IMAGE_HEIGHT", "250")),
        dedup_hours=int(_get("DEDUP_HOURS", "48")),
        dedup_title_threshold=float(_get("DEDUP_TITLE_THRESHOLD", "0.58")),
        semantic_dedup_limit=int(_get("SEMANTIC_DEDUP_LIMIT", "15")),
    )


def load_cities(config_path: Path) -> list[CityConfig]:
    """Load city configurations from YAML."""
    if not config_path.exists():
        raise FileNotFoundError(f"Cities config not found: {config_path}")
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    cities_data = raw.get("cities", [])
    return [CityConfig.model_validate(item) for item in cities_data]
