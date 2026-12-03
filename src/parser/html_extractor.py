"""HTML article body, main image, and listing link extractor using lxml.html."""

from __future__ import annotations

import copy
import json
import re
from typing import Optional
from urllib.parse import urljoin

from lxml import html as lxml_html

from src.models import RawArticle, SourceConfig


def parse_html_bytes(html_bytes: bytes) -> lxml_html.HtmlElement:
    """Decode HTML bytes (respecting declared charset or UTF-8/CP1251 fallback) and parse."""
    head_sample = html_bytes[:4096].decode("ascii", errors="ignore")
    charset_match = re.search(r"charset\s*=\s*['\"]?([a-zA-Z0-9_-]+)", head_sample, re.IGNORECASE)
    candidates = []
    if charset_match:
        candidates.append(charset_match.group(1))
    candidates.extend(["utf-8", "cp1251", "latin-1"])

    text: Optional[str] = None
    for enc in candidates:
        try:
            text = html_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = html_bytes.decode("utf-8", errors="replace")

    return lxml_html.fromstring(text)

_BAD_IMAGE_HINTS = (
    "logo",
    "avatar",
    "person-photo",
    "icon",
    "favicon",
    "sprite",
    "pixel",
    "1x1",
    "placeholder",
    "counter",
    "banner",
)


def _is_usable_image_url(url: str) -> bool:
    low = url.strip().lower()
    if not low or low.startswith("data:") or low.endswith(".svg"):
        return False
    return not any(hint in low for hint in _BAD_IMAGE_HINTS)


def _extract_json_ld_image(doc: lxml_html.HtmlElement) -> Optional[str]:
    scripts = doc.xpath("//script[@type='application/ld+json']/text()")
    for raw in scripts:
        try:
            payload = json.loads(raw)
        except Exception:
            continue
        candidates = payload if isinstance(payload, list) else [payload]
        for obj in candidates:
            if not isinstance(obj, dict):
                continue
            img = obj.get("image")
            if isinstance(img, str) and _is_usable_image_url(img):
                return img.strip()
            if isinstance(img, dict):
                url = img.get("url")
                if isinstance(url, str) and _is_usable_image_url(url):
                    return url.strip()
            if isinstance(img, list):
                for entry in img:
                    if isinstance(entry, str) and _is_usable_image_url(entry):
                        return entry.strip()
                    if isinstance(entry, dict) and isinstance(entry.get("url"), str):
                        if _is_usable_image_url(entry["url"]):
                            return entry["url"].strip()
    return None


def extract_candidate_images(
    doc: lxml_html.HtmlElement,
    page_url: str,
    image_xpath: Optional[str] = None,
) -> list[str]:
    """Collect prioritized, deduplicated featured image URLs from a news article page."""
    candidates: list[str] = []

    def _add(raw_url: str) -> None:
        cleaned = raw_url.strip()
        if cleaned and _is_usable_image_url(cleaned):
            resolved = urljoin(page_url, cleaned)
            if resolved not in candidates:
                candidates.append(resolved)

    if image_xpath:
        for val in doc.xpath(image_xpath):
            raw = val if isinstance(val, str) else (val.attrib.get("src") or val.attrib.get("content") or "")
            _add(str(raw))

    meta_xpaths = [
        "//meta[@property='og:image:secure_url']/@content",
        "//meta[@property='og:image']/@content",
        "//meta[@name='twitter:image']/@content",
        "//meta[@property='twitter:image']/@content",
        "//link[@rel='image_src']/@href",
    ]
    for xp in meta_xpaths:
        for raw in doc.xpath(xp):
            _add(str(raw))

    ld_img = _extract_json_ld_image(doc)
    if ld_img:
        _add(ld_img)

    for container_xp in ("//article//img", "//main//img", "//img"):
        for img_el in doc.xpath(container_xp):
            cls = (img_el.attrib.get("class") or "").lower()
            if "recommend-card" in cls or "person-card" in cls:
                continue
            src = (
                img_el.attrib.get("src")
                or img_el.attrib.get("data-src")
                or img_el.attrib.get("data-original")
                or ""
            )
            _add(src)

    return candidates


def extract_main_image(
    doc: lxml_html.HtmlElement,
    page_url: str,
    image_xpath: Optional[str] = None,
) -> Optional[str]:
    """Find the best featured image on a news article page."""
    candidates = extract_candidate_images(doc, page_url, image_xpath=image_xpath)
    return candidates[0] if candidates else None


def extract_article_text(
    doc: lxml_html.HtmlElement,
    body_xpath: Optional[str] = None,
) -> str:
    """Extract clean article paragraphs while ignoring navigation, scripts, and sidebars."""
    # Work on a deep-copied tree to avoid mutating doc before image extraction
    tree = copy.deepcopy(doc)
    for bad in tree.xpath(
        "//script | //style | //noscript | //nav | //footer | //header | //aside | //form"
    ):
        parent = bad.getparent()
        if parent is not None:
            parent.remove(bad)

    containers: list[lxml_html.HtmlElement] = []
    if body_xpath:
        containers = tree.xpath(body_xpath)
    if not containers:
        containers = tree.xpath(
            "//*[@itemprop='articleBody'] | //article | "
            "//*[contains(@class, 'article-body') or contains(@class, 'article__text') "
            "or contains(@class, 'news-text') or contains(@class, 'entry-content') "
            "or contains(@class, 'post-content')]"
        )

    best_paragraphs: list[str] = []
    search_roots = containers if containers else [tree]
    for root in search_roots:
        paras = [
            re.sub(r"\s+", " ", p.text_content()).strip()
            for p in root.xpath(".//p")
        ]
        paras = [p for p in paras if len(p) >= 25]
        if sum(len(p) for p in paras) > sum(len(p) for p in best_paragraphs):
            best_paragraphs = paras

    if best_paragraphs:
        return "\n\n".join(best_paragraphs)

    # Fallback if site doesn't wrap text in <p> tags
    if containers:
        raw_text = re.sub(r"\s+", " ", containers[0].text_content()).strip()
        return raw_text
    return ""


def enrich_article_from_html(
    article: RawArticle,
    html_bytes: bytes,
    source: SourceConfig,
) -> RawArticle:
    """Populate article body and better main image candidates from its full HTML page."""
    doc = parse_html_bytes(html_bytes)
    extracted_body = extract_article_text(doc, body_xpath=source.body_xpath)
    candidates = extract_candidate_images(doc, article.url, image_xpath=source.image_xpath)
    if article.image_url and article.image_url not in candidates:
        candidates.append(article.image_url)

    return article.model_copy(
        update={
            "body": extracted_body or article.body or article.summary,
            "image_url": candidates[0] if candidates else article.image_url,
            "image_candidates": candidates,
        }
    )


def extract_listing_articles(
    html_bytes: bytes,
    city_id: str,
    source: SourceConfig,
) -> list[RawArticle]:
    """Extract news links/titles from an HTML news index page when no RSS is available."""
    doc = parse_html_bytes(html_bytes)
    articles: list[RawArticle] = []
    seen_urls: set[str] = set()

    if source.item_xpath:
        nodes = doc.xpath(source.item_xpath)
        for node in nodes:
            link_val = ""
            if source.link_xpath:
                links = node.xpath(source.link_xpath)
                if links:
                    link_val = links[0] if isinstance(links[0], str) else (links[0].attrib.get("href") or "")
            else:
                hrefs = node.xpath(".//a/@href")
                link_val = hrefs[0] if hrefs else ""

            title_val = ""
            if source.title_xpath:
                titles = node.xpath(source.title_xpath)
                if titles:
                    title_val = titles[0] if isinstance(titles[0], str) else titles[0].text_content()
            else:
                title_val = node.text_content()

            full_url = urljoin(source.url, str(link_val).strip())
            clean_title = re.sub(r"\s+", " ", str(title_val)).strip()
            if clean_title and full_url.startswith(("http://", "https://")) and full_url not in seen_urls:
                seen_urls.add(full_url)
                articles.append(
                    RawArticle(
                        city_id=city_id,
                        source_name=source.name,
                        url=full_url,
                        title=clean_title,
                    )
                )
        return articles

    # Generic fallback: links inside article/heading elements
    for a in doc.xpath("//article//a[@href] | //h2//a[@href] | //h3//a[@href]"):
        href = urljoin(source.url, (a.attrib.get("href") or "").strip())
        title = re.sub(r"\s+", " ", a.text_content()).strip()
        if len(title) >= 20 and href.startswith(("http://", "https://")) and href not in seen_urls:
            seen_urls.add(href)
            articles.append(
                RawArticle(
                    city_id=city_id,
                    source_name=source.name,
                    url=href,
                    title=title,
                )
            )
    return articles
