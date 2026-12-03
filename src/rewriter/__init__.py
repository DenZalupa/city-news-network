"""Factory for selecting the configured LLM rewriter."""

from __future__ import annotations

from src.models import AppSettings
from src.rewriter.base import BaseRewriter
from src.rewriter.gigachat import GigaChatRewriter, parse_verify_ssl
from src.rewriter.mock_rewriter import MockRewriter
from src.rewriter.yandex_gpt import YandexGPTRewriter


def create_rewriter(settings: AppSettings) -> BaseRewriter:
    """Instantiate the configured rewriter backend."""
    if settings.llm_provider == "yandex":
        return YandexGPTRewriter(
            folder_id=settings.yandex_folder_id,
            api_key=settings.yandex_api_key,
            iam_token=settings.yandex_iam_token,
            model=settings.yandex_model,
        )
    if settings.llm_provider == "gigachat":
        return GigaChatRewriter(
            credentials=settings.gigachat_credentials,
            scope=settings.gigachat_scope,
            model=settings.gigachat_model,
            verify_ssl=parse_verify_ssl(settings.gigachat_verify_ssl),
        )
    if settings.llm_provider == "mock":
        return MockRewriter()
    raise ValueError(f"Unsupported LLM_PROVIDER: {settings.llm_provider}")
