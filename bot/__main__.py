
import asyncio
import logging
import os

from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
)
from aiogram.webhook.aiohttp_server import (
    SimpleRequestHandler,
    setup_application,
)

from bot.carousel import build_albums, post_message
from bot.collector import Collector
from bot.config import load_config
from bot.handlers import images, start, title
from bot.pending import PendingPost, merge_pending

logger = logging.getLogger(__name__)

ADMIN_ID = int(os.environ["ADMIN_ID"])
CHANNEL_ID = os.environ["CHANNEL_ID"]

ASK_TEXT = "📝 Send the post text, or skip it."
ASK_POSITION = "📍 Where should the text go?"

WEBHOOK_PATH = "/webhook"

TEXT_KEYBOARD = InlineKeyboardMarkup(
    inline_keyboard=[
        [
            InlineKeyboardButton(
                text="Skip",
                callback_data=title.SKIP_CALLBACK,
            )
        ]
    ]
)

POSITION_KEYBOARD = InlineKeyboardMarkup(
    inline_keyboard=[
        [
            InlineKeyboardButton(
                text="⬆️ Above the photos",
                callback_data=title.POSITION_ABOVE,
            ),
            InlineKeyboardButton(
                text="⬇️ Below the photos",
                callback_data=title.POSITION_BELOW,
            ),
        ]
    ]
)



async def send_post(
    bot: Bot,
    chat_id: int,
    post: PendingPost,
    position: str,
) -> None:
    destination = CHANNEL_ID if chat_id == ADMIN_ID else chat_id

    if len(post.file_ids) == 1 and not post.body and not post.caption:
        await bot.send_photo(destination, post.file_ids[0])
        return

    try:
        await bot.send_rich_message(
            destination,
            rich_message=post_message(
                post.file_ids,
                post.caption,
                post.body,
                position,
            ),
        )
    except TelegramBadRequest as e:
        logger.warning(
            "Rich post rejected (%s), falling back to media group",
            e,
        )

        caption = "\n\n".join(
            filter(None, [post.body, post.caption])
        ) or None

        for album in build_albums(post.file_ids):
            if len(album) == 1:
                await bot.send_photo(
                    destination,
                    album[0],
                    caption=caption,
                    parse_mode="HTML",
                )
            else:
                media = [
                    InputMediaPhoto(
                        media=file_id,
                        caption=caption if i == 0 else None,
                        parse_mode="HTML" if i == 0 else None,
                    )
                    for i, file_id in enumerate(album)
                ]

                await bot.send_media_group(destination, media)

            caption = None


async def main() -> None:

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    config = load_config()

    base_url = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
    webhook_secret = os.environ.get("WEBHOOK_SECRET", "")
    port = int(os.environ.get("PORT", "10000"))

    if not base_url:
        raise RuntimeError("RENDER_EXTERNAL_URL is missing")

    if not webhook_secret:
        raise RuntimeError("WEBHOOK_SECRET is missing")

    bot = Bot(config.bot_token)

    pending: dict[int, PendingPost] = {}

    async def flush(
        chat_id: int,
        file_ids: list[str],
        caption: str | None,
    ) -> None:

        merge_pending(pending, chat_id, file_ids, caption)

        await bot.send_message(
            chat_id,
            ASK_TEXT,
            reply_markup=TEXT_KEYBOARD,
        )

    async def submit_text(
        chat_id: int,
        body: str | None,
    ) -> bool:

        post = pending.get(chat_id)

        if post is None:
            return False

        post.body = body

        if post.body or post.caption:
            post.awaiting_position = True

            await bot.send_message(
                chat_id,
                ASK_POSITION,
                reply_markup=POSITION_KEYBOARD,
            )

        else:
            pending.pop(chat_id)
            await send_post(bot, chat_id, post, position="above")

        return True

    async def publish(
        chat_id: int,
        position: str,
    ) -> bool:

        post = pending.get(chat_id)

        if post is None or not post.awaiting_position:
            return False

        pending.pop(chat_id)

        await send_post(bot, chat_id, post, position)

        return True

    collector = Collector(flush)

    dp = Dispatcher(
        collector=collector,
        submit_text=submit_text,
        publish=publish,
    )

    dp.include_routers(
        start.router,
        images.router,
        title.router,
    )

    async def on_startup(bot: Bot) -> None:
        webhook_url = f"{base_url}{WEBHOOK_PATH}"

        await bot.set_webhook(
            url=webhook_url,
            secret_token=webhook_secret,
            allowed_updates=dp.resolve_used_update_types(),
        )

        logger.info("Webhook configured: %s", webhook_url)

    dp.startup.register(on_startup)

    app = web.Application()

    async def health(request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"})

    app.router.add_get("/", health)

    webhook_handler = SimpleRequestHandler(
        dispatcher=dp,
        bot=bot,
        secret_token=webhook_secret,
        handle_in_background=False,
    )

    webhook_handler.register(
        app,
        path=WEBHOOK_PATH,
    )

    setup_application(app, dp, bot=bot)

    logger.info("Starting webhook server on port %s", port)

    await web._run_app(
        app,
        host="0.0.0.0",
        port=port,
    )


if __name__ == "__main__":
    asyncio.run(main())
    
