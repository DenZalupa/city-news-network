"""Telegram pre-moderation bot (aiogram 3.x) for reviewing and publishing city news drafts."""

from __future__ import annotations

import asyncio
import html
import logging
from pathlib import Path
from typing import Iterable

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

from src.models import AppSettings, CityConfig, DraftRecord, DraftStatus, RawArticle
from src.publishers.base import BasePublisher, PublishResult
from src.rewriter.base import BaseRewriter
from src.storage import NewsStorage

logger = logging.getLogger(__name__)


def build_moderation_keyboard(draft_id: int) -> InlineKeyboardMarkup:
    """Create inline moderation controls for a pending draft."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Опубликовать",
                    callback_data=f"mod:approve:{draft_id}",
                ),
                InlineKeyboardButton(
                    text="🔄 Переписать",
                    callback_data=f"mod:rewrite:{draft_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="❌ Пропустить",
                    callback_data=f"mod:reject:{draft_id}",
                ),
            ],
        ]
    )


def format_moderation_text(
    draft: DraftRecord,
    status_badge: str = "",
    max_len: int = 1000,
) -> str:
    """Format draft preview in HTML for Telegram moderation message."""
    post_text = draft.to_rewritten_post().format_text()
    header = (
        f"🏙 <b>{html.escape(draft.city_name)}</b> · "
        f"<i>{html.escape(draft.source_name)}</i> (#{draft.id})"
    )
    if status_badge:
        header = f"{status_badge}\n{header}"

    footer = f'🔗 <a href="{html.escape(draft.source_url)}">Первоисточник</a>'
    overhead = len(header) + len(footer) + 12
    allowed_body = max(120, max_len - overhead)
    escaped_body = html.escape(post_text)
    if len(escaped_body) > allowed_body:
        escaped_body = escaped_body[: allowed_body - 3].rsplit(" ", 1)[0] + "..."

    return f"{header}\n\n{escaped_body}\n\n{footer}"


def publish_draft_to_targets(
    draft: DraftRecord,
    city: CityConfig,
    publishers: Iterable[BasePublisher],
    storage: NewsStorage,
) -> list[PublishResult]:
    """Run all configured publishers synchronously and record draft outcome."""
    results: list[PublishResult] = []
    any_success = False
    errors: list[str] = []

    for pub in publishers:
        try:
            res = pub.publish(draft, city)
            results.append(res)
            if res.success:
                any_success = True
            elif res.details:
                errors.append(f"{pub.name}: {res.details}")
        except Exception as exc:
            logger.exception("Publisher %s failed on draft %s", pub.name, draft.id)
            results.append(
                PublishResult(
                    publisher=pub.name,
                    success=False,
                    destination="",
                    details=str(exc),
                )
            )
            errors.append(f"{pub.name}: {exc}")

    if any_success and not errors:
        storage.set_draft_status(draft.id, DraftStatus.PUBLISHED)
    elif any_success:
        storage.set_draft_status(draft.id, DraftStatus.PUBLISHED, error_message="; ".join(errors))
    else:
        storage.set_draft_status(
            draft.id,
            DraftStatus.FAILED,
            error_message="; ".join(errors) or "No publishers succeeded",
        )
    return results


async def send_draft_for_moderation(
    bot: Bot,
    mod_chat_id: str,
    draft: DraftRecord,
    storage: NewsStorage,
) -> Message:
    """Send a pending draft (with image when available) to the editor chat."""
    keyboard = build_moderation_keyboard(draft.id)
    has_photo = bool(draft.image_path and Path(draft.image_path).exists())

    if has_photo and draft.image_path:
        caption = format_moderation_text(draft, max_len=1000)
        msg = await bot.send_photo(
            chat_id=mod_chat_id,
            photo=FSInputFile(draft.image_path),
            caption=caption,
            parse_mode="HTML",
            reply_markup=keyboard,
        )
    else:
        text = format_moderation_text(draft, max_len=3900)
        msg = await bot.send_message(
            chat_id=mod_chat_id,
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=keyboard,
        )

    storage.set_moderation_message_id(draft.id, msg.message_id)
    return msg


async def _update_moderation_message(
    callback: CallbackQuery,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    msg = callback.message
    if not isinstance(msg, Message):
        return
    if msg.photo:
        await msg.edit_caption(caption=text, parse_mode="HTML", reply_markup=reply_markup)
    else:
        await msg.edit_text(
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=reply_markup,
        )


def create_moderation_router(
    settings: AppSettings,
    cities_by_id: dict[str, CityConfig],
    storage: NewsStorage,
    rewriter: BaseRewriter,
    publishers: list[BasePublisher],
) -> Router:
    """Build aiogram router handling editor callbacks and status commands."""
    router = Router()

    @router.message(Command("start", "status"))
    async def cmd_status(message: Message) -> None:
        pending = len(storage.list_drafts(DraftStatus.PENDING, limit=500))
        published = len(storage.list_drafts(DraftStatus.PUBLISHED, limit=500))
        pubs = ", ".join(p.name for p in publishers) or "нет"
        await message.answer(
            f"Бот предмодерации сетки городских каналов активен.\n"
            f"Городов в конфиге: {len(cities_by_id)}\n"
            f"Ожидают проверки: {pending}\n"
            f"Опубликовано/экспортировано: {published}\n"
            f"Активные каналы доставки: {pubs}"
        )

    @router.callback_query(F.data.startswith("mod:"))
    async def handle_moderation_action(callback: CallbackQuery) -> None:
        allowed_chat = settings.tg_mod_chat_id.strip()
        if allowed_chat and callback.message:
            if str(callback.message.chat.id) != allowed_chat:
                await callback.answer("Нет доступа к этому чату модерации", show_alert=True)
                return

        parts = (callback.data or "").split(":")
        if len(parts) != 3:
            await callback.answer("Некорректная команда")
            return

        _, action, draft_id_raw = parts
        try:
            draft_id = int(draft_id_raw)
        except ValueError:
            await callback.answer("Некорректный ID черновика")
            return

        draft = storage.get_draft(draft_id)
        if not draft:
            await callback.answer("Черновик не найден в базе", show_alert=True)
            return

        city = cities_by_id.get(draft.city_id)
        if not city:
            await callback.answer(f"Город {draft.city_id} не найден в cities.yaml", show_alert=True)
            return

        if action == "reject":
            storage.set_draft_status(draft.id, DraftStatus.REJECTED)
            updated = storage.get_draft(draft.id) or draft
            limit = 1000 if (isinstance(callback.message, Message) and callback.message.photo) else 3900
            await _update_moderation_message(
                callback,
                format_moderation_text(updated, status_badge="❌ <b>Отклонено</b>", max_len=limit),
                reply_markup=None,
            )
            await callback.answer("Новость пропущена")
            return

        if action == "rewrite":
            await callback.answer("Переписываю текст...")
            article = RawArticle(
                city_id=draft.city_id,
                source_name=draft.source_name,
                url=draft.source_url,
                title=draft.original_title,
                body=draft.original_body,
                image_url=draft.image_url,
            )
            rewritten = await asyncio.to_thread(
                rewriter.rewrite,
                article,
                city,
                "Сделай другую подачу и другой заголовок, сохранив все факты и цифры.",
            )
            updated = storage.update_draft_rewrite(draft.id, rewritten) or draft
            limit = 1000 if (isinstance(callback.message, Message) and callback.message.photo) else 3900
            await _update_moderation_message(
                callback,
                format_moderation_text(
                    updated,
                    status_badge="🔄 <b>Новый вариант текста</b>",
                    max_len=limit,
                ),
                reply_markup=build_moderation_keyboard(draft.id),
            )
            return

        if action == "approve":
            await callback.answer("Публикую...")
            results = await asyncio.to_thread(
                publish_draft_to_targets,
                draft,
                city,
                publishers,
                storage,
            )
            updated = storage.get_draft(draft.id) or draft
            ok_names = [f"{r.publisher} ({r.destination})" for r in results if r.success]
            fail_names = [f"{r.publisher}: {r.details}" for r in results if not r.success]

            if ok_names and not fail_names:
                badge = f"✅ <b>Опубликовано:</b> {html.escape(', '.join(ok_names))}"
                markup = None
            elif ok_names:
                badge = (
                    f"⚠️ <b>Частично:</b> {html.escape(', '.join(ok_names))}\n"
                    f"Ошибки: {html.escape('; '.join(fail_names))}"
                )
                markup = None
            else:
                badge = f"❗ <b>Ошибка доставки:</b> {html.escape('; '.join(fail_names))}"
                markup = build_moderation_keyboard(draft.id)

            limit = 1000 if (isinstance(callback.message, Message) and callback.message.photo) else 3900
            await _update_moderation_message(
                callback,
                format_moderation_text(updated, status_badge=badge, max_len=limit),
                reply_markup=markup,
            )
            return

        await callback.answer("Неизвестное действие")

    return router


async def dispatch_unnotified_drafts(
    bot: Bot,
    mod_chat_id: str,
    storage: NewsStorage,
) -> int:
    """Send all pending drafts that haven't been delivered to Telegram yet."""
    sent = 0
    for draft in storage.list_drafts(DraftStatus.PENDING, limit=50):
        if draft.moderation_message_id is None:
            try:
                await send_draft_for_moderation(bot, mod_chat_id, draft, storage)
                sent += 1
                await asyncio.sleep(0.4)
            except Exception:
                logger.exception("Failed to send draft %s to moderation", draft.id)
    return sent


async def run_moderation_loop(
    settings: AppSettings,
    cities_by_id: dict[str, CityConfig],
    storage: NewsStorage,
    rewriter: BaseRewriter,
    publishers: list[BasePublisher],
    pipeline_callback=None,
) -> None:
    """Start aiogram polling along with background draft dispatcher (and optional scraper loop)."""
    if not settings.tg_mod_bot_token or not settings.tg_mod_chat_id:
        raise ValueError("TG_MOD_BOT_TOKEN and TG_MOD_CHAT_ID are required to run moderation bot")

    bot = Bot(token=settings.tg_mod_bot_token)
    dp = Dispatcher()
    dp.include_router(
        create_moderation_router(
            settings=settings,
            cities_by_id=cities_by_id,
            storage=storage,
            rewriter=rewriter,
            publishers=publishers,
        )
    )

    stop_event = asyncio.Event()

    async def _background_worker() -> None:
        last_pipeline_run = 0.0
        interval_sec = max(60, settings.poll_interval_minutes * 60)
        while not stop_event.is_set():
            try:
                now = asyncio.get_running_loop().time()
                if pipeline_callback is not None and (last_pipeline_run == 0.0 or now - last_pipeline_run >= interval_sec):
                    await asyncio.to_thread(pipeline_callback)
                    last_pipeline_run = asyncio.get_running_loop().time()
                await dispatch_unnotified_drafts(bot, settings.tg_mod_chat_id, storage)
            except Exception:
                logger.exception("Error in moderation background worker")
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=15.0)
            except asyncio.TimeoutError:
                pass

    worker_task = asyncio.create_task(_background_worker())
    try:
        await dp.start_polling(bot)
    finally:
        stop_event.set()
        worker_task.cancel()
        await bot.session.close()
