"""Local filesystem publisher exporting ready post text, image, metadata, and HTML preview."""

from __future__ import annotations

import html
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from src.models import CityConfig, DraftRecord
from src.publishers.base import BasePublisher, PublishResult


def _safe_slug(text: str, max_len: int = 40) -> str:
    slug = re.sub(r"[^a-zA-Zа-яА-Я0-9_-]+", "_", text.strip()).strip("_")
    return slug[:max_len] or "post"


def render_preview_html(export_dir: Path) -> Path:
    """Scan exported post bundles and build a clean visual preview.html."""
    metas: list[tuple[Path, dict, str]] = []
    for meta_file in export_dir.rglob("meta.json"):
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        post_dir = meta_file.parent
        post_txt_path = post_dir / "post.txt"
        post_text = post_txt_path.read_text(encoding="utf-8") if post_txt_path.exists() else ""
        metas.append((post_dir, meta, post_text))

    metas.sort(key=lambda item: item[1].get("exported_at", ""), reverse=True)

    cards_html: list[str] = []
    for idx, (post_dir, meta, post_text) in enumerate(metas[:100]):
        rel_dir = post_dir.relative_to(export_dir).as_posix()
        img_tag = ""
        for candidate in ("image.jpg", "image.png", "image.webp"):
            if (post_dir / candidate).exists():
                img_tag = f'<img src="{html.escape(rel_dir)}/{candidate}" alt="news image">'
                break

        city_name = html.escape(str(meta.get("city_name") or meta.get("city_id") or ""))
        source_name = html.escape(str(meta.get("source_name") or ""))
        source_url = html.escape(str(meta.get("source_url") or "#"))
        escaped_text = html.escape(post_text)

        cards_html.append(
            f"""
            <article class="card">
              {img_tag}
              <div class="card-body">
                <div class="meta">
                  <span class="badge">{city_name}</span>
                  <span class="source">{source_name}</span>
                  <a href="{source_url}" target="_blank" rel="noopener">Источник ↗</a>
                </div>
                <pre class="post-text" id="post-{idx}">{escaped_text}</pre>
                <button class="copy-btn" onclick="copyPost('post-{idx}', this)">Скопировать текст</button>
              </div>
            </article>
            """
        )

    page = f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>City News Network — Предпросмотр постов</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 24px; }}
    h1 {{ margin: 0 0 8px; font-size: 24px; }}
    .sub {{ color: #94a3b8; margin-bottom: 24px; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(360px, 1fr)); gap: 20px; }}
    .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 14px; overflow: hidden; display: flex; flex-direction: column; }}
    .card img {{ width: 100%; height: 220px; object-fit: cover; background: #0b1120; }}
    .card-body {{ padding: 16px; display: flex; flex-direction: column; gap: 12px; flex: 1; }}
    .meta {{ display: flex; align-items: center; gap: 8px; font-size: 13px; color: #94a3b8; flex-wrap: wrap; }}
    .meta a {{ color: #38bdf8; text-decoration: none; margin-left: auto; }}
    .badge {{ background: #0284c7; color: #fff; padding: 2px 8px; border-radius: 999px; font-weight: 600; font-size: 12px; }}
    .post-text {{ white-space: pre-wrap; font-family: inherit; font-size: 14px; line-height: 1.5; margin: 0; flex: 1; color: #f1f5f9; }}
    .copy-btn {{ background: #22c55e; color: #052e16; border: 0; border-radius: 8px; padding: 10px 14px; font-weight: 700; cursor: pointer; }}
    .copy-btn:hover {{ background: #4ade80; }}
  </style>
</head>
<body>
  <h1>Готовые посты для публикации в MAX</h1>
  <div class="sub">Всего экспортировано постов: {len(metas)}. Картинки сохранены рядом с текстами в папке ready_posts.</div>
  <div class="grid">
    {''.join(cards_html) if cards_html else '<p>Пока нет сохранённых постов.</p>'}
  </div>
  <script>
    function copyPost(id, btn) {{
      const el = document.getElementById(id);
      navigator.clipboard.writeText(el.innerText).then(() => {{
        const orig = btn.innerText;
        btn.innerText = 'Скопировано!';
        setTimeout(() => btn.innerText = orig, 1500);
      }});
    }}
  </script>
</body>
</html>
"""
    preview_path = export_dir / "preview.html"
    preview_path.write_text(page, encoding="utf-8")
    return preview_path


class LocalExportPublisher(BasePublisher):
    """Writes approved drafts as ready-to-post bundles (post.txt + image.jpg + meta.json)."""

    name = "local_export"

    def __init__(self, export_dir: Path) -> None:
        self.export_dir = export_dir

    def publish(self, draft: DraftRecord, city: CityConfig) -> PublishResult:
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        folder_name = f"{draft.id:05d}_{_safe_slug(draft.rewritten_title)}"
        target_dir = self.export_dir / city.id / date_str / folder_name
        target_dir.mkdir(parents=True, exist_ok=True)

        text_content = draft.to_rewritten_post().format_text(
            source_url=draft.source_url,
            include_source=False,
        )
        (target_dir / "post.txt").write_text(text_content, encoding="utf-8")

        exported_image = None
        if draft.image_path:
            src_img = Path(draft.image_path)
            if src_img.exists():
                dst_img = target_dir / f"image{src_img.suffix or '.jpg'}"
                shutil.copy2(src_img, dst_img)
                exported_image = str(dst_img)

        meta = {
            "draft_id": draft.id,
            "city_id": city.id,
            "city_name": city.name,
            "source_name": draft.source_name,
            "source_url": draft.source_url,
            "title": draft.rewritten_title,
            "image_file": exported_image,
            "exported_at": datetime.now(timezone.utc).isoformat(),
        }
        (target_dir / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        render_preview_html(self.export_dir)

        return PublishResult(
            publisher=self.name,
            success=True,
            destination=str(target_dir),
            external_id=str(draft.id),
            details="Saved ready post bundle locally",
        )
