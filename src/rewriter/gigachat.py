"""Sber GigaChat REST API client with OAuth token caching and SSL configuration."""

from __future__ import annotations

import time
import uuid
from typing import Optional, Union

import requests
import urllib3

from src.models import CityConfig, RawArticle, RewrittenPost
from src.rewriter.base import BaseRewriter, build_prompts, parse_rewriter_json

GIGACHAT_OAUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
GIGACHAT_CHAT_URL = "https://gigachat.devices.sberbank.ru/api/v1/chat/completions"


def parse_verify_ssl(raw: str) -> Union[bool, str]:
    low = raw.strip().lower()
    if low in ("false", "0", "no", ""):
        return False
    if low in ("true", "1", "yes"):
        return True
    return raw.strip()


class GigaChatRewriter(BaseRewriter):
    """Rewrites news articles via Sber GigaChat REST API."""

    def __init__(
        self,
        credentials: str,
        scope: str = "GIGACHAT_API_PERS",
        model: str = "GigaChat-2",
        verify_ssl: Union[bool, str] = False,
        temperature: float = 0.4,
        timeout: int = 30,
        oauth_url: str = GIGACHAT_OAUTH_URL,
        chat_url: str = GIGACHAT_CHAT_URL,
    ) -> None:
        if not credentials:
            raise ValueError("GIGACHAT_CREDENTIALS is required for GigaChatRewriter")

        self.credentials = credentials
        self.scope = scope
        self.model = model
        self.verify_ssl = verify_ssl
        self.temperature = temperature
        self.timeout = timeout
        self.oauth_url = oauth_url
        self.chat_url = chat_url

        self._access_token: Optional[str] = None
        self._token_expires_at: float = 0.0

        if self.verify_ssl is False:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    def _get_token(self, force_refresh: bool = False) -> str:
        now = time.time()
        if not force_refresh and self._access_token and now < self._token_expires_at - 60:
            return self._access_token

        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "RqUID": str(uuid.uuid4()),
            "Authorization": f"Basic {self.credentials}",
        }
        resp = requests.post(
            self.oauth_url,
            headers=headers,
            data={"scope": self.scope},
            timeout=self.timeout,
            verify=self.verify_ssl,
        )
        resp.raise_for_status()
        payload = resp.json()
        self._access_token = payload["access_token"]
        expires_at_ms = payload.get("expires_at")
        if expires_at_ms:
            self._token_expires_at = float(expires_at_ms) / 1000.0
        else:
            self._token_expires_at = now + 1800
        assert self._access_token is not None
        return self._access_token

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
        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

        token = self._get_token()
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
        }
        resp = requests.post(
            self.chat_url,
            headers=headers,
            json=payload,
            timeout=self.timeout,
            verify=self.verify_ssl,
        )
        if resp.status_code == 401:
            token = self._get_token(force_refresh=True)
            headers["Authorization"] = f"Bearer {token}"
            resp = requests.post(
                self.chat_url,
                headers=headers,
                json=payload,
                timeout=self.timeout,
                verify=self.verify_ssl,
            )

        resp.raise_for_status()
        data = resp.json()
        raw_text = data["choices"][0]["message"]["content"]
        return parse_rewriter_json(
            raw_text=raw_text,
            default_hashtags=city.hashtags,
            fallback_title=article.title,
        )
