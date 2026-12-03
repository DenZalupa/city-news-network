"""HTTP fetching, optional browser fallback, and Pillow image validation/conversion."""

from __future__ import annotations

import hashlib
import io
import logging
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import requests
from PIL import Image

logger = logging.getLogger(__name__)

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
}


class WebFetcher:
    """Fetches feeds, article pages, and images with optional curl_cffi / Playwright fallback."""

    def __init__(self, timeout: int = 8) -> None:
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(_DEFAULT_HEADERS)
        self._failed_image_hosts: dict[str, int] = {}

    def fetch_bytes(
        self,
        url: str,
        use_browser: bool = False,
        referer: Optional[str] = None,
    ) -> bytes:
        """Download URL content as bytes, falling back to curl_cffi or Playwright when needed."""
        if use_browser:
            return self._fetch_with_playwright(url)

        extra_headers = {"Referer": referer} if referer else {}
        try:
            resp = self.session.get(url, headers=extra_headers, timeout=self.timeout)
            if resp.status_code in (403, 429, 503):
                logger.info("HTTP %s for %s; trying curl_cffi fallback", resp.status_code, url)
                alt = self._fetch_with_curl_cffi(url, timeout=self.timeout, referer=referer)
                if alt is not None:
                    return alt
            resp.raise_for_status()
            return resp.content
        except (requests.exceptions.SSLError, requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            logger.info("requests error for %s (%s); trying curl_cffi fallback", url, type(exc).__name__)
            alt = self._fetch_with_curl_cffi(url, timeout=self.timeout, referer=referer)
            if alt is not None:
                return alt
            raise

    @staticmethod
    def _fetch_with_curl_cffi(
        url: str,
        timeout: int = 8,
        referer: Optional[str] = None,
    ) -> Optional[bytes]:
        try:
            from curl_cffi import requests as cffi_requests  # type: ignore

            headers = {"Referer": referer} if referer else None
            resp = cffi_requests.get(url, impersonate="chrome", headers=headers, timeout=timeout)
            if resp.status_code < 400:
                return resp.content
        except Exception as exc:
            logger.debug("curl_cffi fallback skipped/failed for %s: %s", url, exc)
        return None

    @staticmethod
    def _fetch_with_playwright(url: str) -> bytes:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError(
                "Playwright не установлен. Установите playwright или отключите use_browser."
            ) from exc

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(locale="ru-RU")
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1500)
            content = page.content().encode("utf-8")
            browser.close()
            return content

    def download_and_prepare_image(
        self,
        image_url: str,
        output_dir: Path,
        min_width: int = 400,
        min_height: int = 250,
        referer: Optional[str] = None,
    ) -> Optional[Path]:
        """Download image, verify minimum dimensions, and save as normalized JPEG."""
        host = urlparse(image_url).netloc.lower()
        if host and self._failed_image_hosts.get(host, 0) >= 2:
            logger.info("Skipping temporarily unreachable image host %s", host)
            return None

        try:
            raw = self.fetch_bytes(image_url, use_browser=False, referer=referer)
        except Exception as exc:
            if host:
                self._failed_image_hosts[host] = self._failed_image_hosts.get(host, 0) + 1
            logger.warning("Failed to download image %s: %s", image_url, exc)
            return None

        return validate_and_save_image(
            image_bytes=raw,
            image_key=image_url,
            output_dir=output_dir,
            min_width=min_width,
            min_height=min_height,
        )


def validate_and_save_image(
    image_bytes: bytes,
    image_key: str,
    output_dir: Path,
    min_width: int = 400,
    min_height: int = 250,
) -> Optional[Path]:
    """Validate image bytes with Pillow, reject tiny thumbnails, and store as JPEG."""
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            width, height = img.size
            if width < min_width or height < min_height:
                logger.info(
                    "Rejected small image %s (%dx%d < %dx%d)",
                    image_key,
                    width,
                    height,
                    min_width,
                    min_height,
                )
                return None

            output_dir.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha1(image_key.encode("utf-8")).hexdigest()[:16]
            target_path = output_dir / f"{digest}.jpg"

            if img.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", img.size, (255, 255, 255))
                converted = img.convert("RGBA")
                bg.paste(converted, mask=converted.split()[-1])
                rgb_img = bg
            elif img.mode != "RGB":
                rgb_img = img.convert("RGB")
            else:
                rgb_img = img

            rgb_img.save(target_path, format="JPEG", quality=90, optimize=True)
            return target_path
    except Exception as exc:
        logger.warning("Invalid image payload for %s: %s", image_key, exc)
        return None
