"""RSS 2.0 and Atom feed parser built on lxml.etree."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Optional
from urllib.parse import urljoin

from dateutil import parser as date_parser
from lxml import etree, html as lxml_html

from src.models import RawArticle


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _child_text(element: etree._Element, names: tuple[str, ...]) -> str:
    for child in element:
        if _local_name(child.tag) in names:
            return "".join(child.itertext()).strip()
    return ""


def _clean_html_fragment(raw: str) -> tuple[str, Optional[str]]:
    """Strip HTML tags to plain text and return the first embedded image URL if present."""
    if not raw.strip():
        return "", None
    try:
        doc = lxml_html.fromstring(raw)
    except Exception:
        return re.sub(r"<[^>]+>", " ", raw).strip(), None

    first_img: Optional[str] = None
    for img in doc.xpath(".//img/@src"):
        src = str(img).strip()
        if src and not src.startswith("data:"):
            first_img = src
            break
    text = re.sub(r"\s+", " ", doc.text_content()).strip()
    return text, first_img


def _extract_feed_image(item: etree._Element, base_url: str, fallback_img: Optional[str]) -> Optional[str]:
    for child in item:
        name = _local_name(child.tag)
        if name == "enclosure":
            mime = (child.attrib.get("type") or "").lower()
            url = (child.attrib.get("url") or "").strip()
            if url and (not mime or mime.startswith("image/")):
                return urljoin(base_url, url)
        elif name in ("content", "thumbnail"):
            # Matches media:content / media:thumbnail
            url = (child.attrib.get("url") or "").strip()
            medium = (child.attrib.get("medium") or "").lower()
            mime = (child.attrib.get("type") or "").lower()
            if url and (medium in ("", "image") or mime.startswith("image/")):
                return urljoin(base_url, url)
        elif name == "link" and child.attrib.get("rel") == "enclosure":
            url = (child.attrib.get("href") or "").strip()
            if url:
                return urljoin(base_url, url)

    if fallback_img:
        return urljoin(base_url, fallback_img)
    return None


def _parse_date(raw_date: str) -> Optional[datetime]:
    if not raw_date:
        return None
    try:
        return date_parser.parse(raw_date)
    except Exception:
        return None


def parse_rss_or_atom(
    xml_bytes: bytes,
    city_id: str,
    source_name: str,
    feed_url: str,
) -> list[RawArticle]:
    """Parse RSS 2.0 or Atom XML payload into normalized RawArticle items."""
    parser = etree.XMLParser(recover=True, resolve_entities=False, no_network=True)
    root = etree.fromstring(xml_bytes, parser=parser)
    if root is None:
        return []

    root_name = _local_name(root.tag)
    articles: list[RawArticle] = []

    if root_name == "feed":
        # Atom feed
        entries = [el for el in root if _local_name(el.tag) == "entry"]
        for entry in entries:
            title = _child_text(entry, ("title",))
            link = ""
            for child in entry:
                if _local_name(child.tag) == "link":
                    rel = child.attrib.get("rel", "alternate")
                    href = (child.attrib.get("href") or "").strip()
                    if href and rel in ("alternate", ""):
                        link = urljoin(feed_url, href)
                        break
            raw_summary = _child_text(entry, ("content", "summary"))
            summary, embedded_img = _clean_html_fragment(raw_summary)
            image_url = _extract_feed_image(entry, feed_url, embedded_img)
            published_at = _parse_date(_child_text(entry, ("published", "updated")))
            if title and link:
                articles.append(
                    RawArticle(
                        city_id=city_id,
                        source_name=source_name,
                        url=link,
                        title=title,
                        summary=summary,
                        image_url=image_url,
                        published_at=published_at,
                    )
                )
        return articles

    # RSS 2.0 / RDF
    items = root.xpath(".//*[local-name()='item']")
    for item in items:
        title = _child_text(item, ("title",))
        link = _child_text(item, ("link", "guid"))
        if link:
            link = urljoin(feed_url, link)
        raw_desc = _child_text(item, ("encoded", "full-text", "description"))
        summary, embedded_img = _clean_html_fragment(raw_desc)
        image_url = _extract_feed_image(item, feed_url, embedded_img)
        published_at = _parse_date(_child_text(item, ("pubdate", "date", "published")))
        if title and link.startswith(("http://", "https://")):
            articles.append(
                RawArticle(
                    city_id=city_id,
                    source_name=source_name,
                    url=link,
                    title=title,
                    summary=summary,
                    image_url=image_url,
                    published_at=published_at,
                )
            )
    return articles
