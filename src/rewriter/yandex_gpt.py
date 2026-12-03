"""YandexGPT REST API client for news filtering and rewriting."""

from __future__ import annotations

from typing import Optional

import requests

from src.models import CityConfig, RawArticle, RewrittenPost
from src.rewriter.base import BaseRewriter, build_prompts, parse_rewriter_json

YANDEX_COMPLETION_URL = "https://llm.api.cloud.yandex.net/foundationModels/v1/completion"


class YandexGPTRewriter(BaseRewriter):
    """Rewrites news articles via Yandex Cloud Foundation Models REST API."""

    def __init__(
        self,
        folder_id: str,
        api_key: str = "",
        iam_token: str = "",
        model: str = "yandexgpt-lite",
        temperature: float = 0.35,
        max_tokens: int = 900,
        timeout: int = 30,
        endpoint_url: str = YANDEX_COMPLETION_URL,
    ) -> None:
        if not folder_id:
            raise ValueError("YANDEX_FOLDER_ID is required for YandexGPTRewriter")
        if not api_key and not iam_token:
            raise ValueError("Set YANDEX_API_KEY or YANDEX_IAM_TOKEN for YandexGPTRewriter")

        self.folder_id = folder_id
        self.api_key = api_key
        self.iam_token = iam_token
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.endpoint_url = endpoint_url

    def _auth_header(self) -> str:
        if self.api_key:
            return f"Api-Key {self.api_key}"
        return f"Bearer {self.iam_token}"

    def build_payload(self, system_prompt: str, user_prompt: str) -> dict:
        return {
            "modelUri": f"gpt://{self.folder_id}/{self.model}",
            "completionOptions": {
                "stream": False,
                "temperature": self.temperature,
                "maxTokens": self.max_tokens,
            },
            "messages": [
                {"role": "system", "text": system_prompt},
                {"role": "user", "text": user_prompt},
            ],
        }

    def rewrite(
        self,
        article: RawArticle,
        city: CityConfig,
        variation_hint: str = "",
        recent_titles: Optional[list[str]] = None,
    ) -> RewrittenPost:
        system_prompt, user_prompt = build_prompts(
            article,
            city,
            variation_hint=variation_hint,
            recent_titles=recent_titles,
        )
        headers = {
            "Content-Type": "application/json",
            "Authorization": self._auth_header(),
        }
        payload = self.build_payload(system_prompt, user_prompt)
        resp = requests.post(
            self.endpoint_url,
            headers=headers,
            json=payload,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        raw_text = data["result"]["alternatives"][0]["message"]["text"]
        return parse_rewriter_json(
            raw_text=raw_text,
            default_hashtags=city.hashtags,
            fallback_title=article.title,
        )
