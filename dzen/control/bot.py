"""Aiogram 3. Единственный собеседник — владелец в личном чате с ботом."""

import asyncio
import io
import time
from collections.abc import Callable
from sqlite3 import Connection, Row
from zipfile import ZIP_STORED, ZipFile

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    LinkPreviewOptions,
    Message,
    Update,
)
from PIL import Image

from ..automation import editions as ed
from ..automation.adapters import bundle
from ..automation.releases import PENDING, check_approval
from ..automation.settings import control, effective, error
from ..config import Settings
from ..queue import Blocked
from ..visuals import files
from .actions import prompt, route, submit
from .notifications import notify, pause_telegram
from .views import Screen

NO_LINKS = LinkPreviewOptions(is_disabled=True)


def defer_panel(db: Connection, now: int) -> bool:
    """Во время паузы оставляем одно напоминание вместо повторных обращений."""
    after = control(db)["telegram_after"]
    if after <= now:
        return False
    notify(
        db,
        f"panel:{after}",
        "Связь с пультом восстановлена. Перед повтором команды сверьте состояние через /menu.",
        now,
    )
    return True


def buttons(screen: Screen) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=text, callback_data=callback) for text, callback in line]
            for line in screen.keyboard()
        ]
    )


def attachment(db: Connection, cfg: Settings, aid: int) -> BufferedInputFile:
    row = ed.get(db, aid)
    if row["state"] not in PENDING | {"blocked"}:
        raise Blocked("Комплект ещё не передан")
    check_approval(db, cfg, row)
    source = bundle(ed.package(db, cfg, row), cfg.home, approved=True)
    stream = io.BytesIO()
    with ZipFile(stream, "w", compression=ZIP_STORED) as archive:
        for name in ("preview.html", "article.txt", "blocks.json", "cover.webp", "detail.webp"):
            archive.writestr(name, (source / name).read_bytes())
    return BufferedInputFile(stream.getvalue(), filename=f"article-{aid}-v{row['version']}.zip")


def photo(db: Connection, cfg: Settings, aid: int, role: str) -> tuple[BufferedInputFile, str]:
    available = files(db, cfg, aid)
    if role not in available:
        raise Blocked("Нет проверенного изображения")
    info, path = available[role]
    # Только уменьшение готовой облачной иллюстрации для просмотра в Telegram.
    stream = io.BytesIO()
    with Image.open(path) as source:
        source.thumbnail((1280, 1280))
        source.convert("RGB").save(stream, "JPEG", quality=88)
    return BufferedInputFile(stream.getvalue(), filename=role + ".jpg"), f"№{aid} · {info['alt']}"[
        :450
    ]


def session(db: Connection, owner: int) -> Row:
    return db.execute("SELECT * FROM telegram_panel WHERE owner=?", (owner,)).fetchone()


def changed(exc: TelegramBadRequest) -> bool:
    if "message is not modified" in exc.message.lower():
        return False
    if (
        "message to edit not found" in exc.message.lower()
        or "can't be edited" in exc.message.lower()
    ):
        return True
    raise exc


async def render(
    db: Connection, cfg: Settings, bot: Bot, owner: int, screen: Screen, now: int
) -> None:
    if defer_panel(db, now):
        return
    view = session(db, owner)
    anchor = view["message"]
    markup = buttons(screen)
    content = screen.text
    if len(content.encode("utf-16-le")) > 8192:
        content = content[:1850] + "…"
    if anchor:
        try:
            await bot.edit_message_text(
                content,
                chat_id=owner,
                message_id=anchor,
                reply_markup=markup,
                link_preview_options=NO_LINKS,
            )
        except TelegramBadRequest as exc:
            if changed(exc):
                anchor = None
    if not anchor:
        sent = await bot.send_message(
            owner, content, reply_markup=markup, link_preview_options=NO_LINKS, protect_content=True
        )
        anchor = sent.message_id
    with db:
        db.execute(
            """UPDATE telegram_panel SET message=?,action=?,expires=? WHERE owner=?""",
            (anchor, screen.prompt or None, now + 600 if screen.prompt else 0, owner),
        )
    if screen.photo:
        image, caption = photo(db, cfg, *screen.photo)
        pointer = view["picture"]
        if pointer:
            try:
                await bot.edit_message_media(
                    InputMediaPhoto(media=image, caption=caption), chat_id=owner, message_id=pointer
                )
            except TelegramBadRequest as exc:
                if changed(exc):
                    pointer = None
        if not pointer:
            sent = await bot.send_photo(owner, image, caption=caption, protect_content=True)
            with db:
                db.execute(
                    "UPDATE telegram_panel SET picture=? WHERE owner=?", (sent.message_id, owner)
                )
    if screen.document:
        # Комплект владелец должен сохранить на диске для переноса в Студию.
        await bot.send_document(owner, attachment(db, cfg, screen.document), protect_content=False)


def dispatcher(
    db: Connection, cfg: Settings, owner: int, *, clock: Callable[[], float] = time.time
) -> Dispatcher:
    if type(owner) is not int or owner <= 0:
        raise Blocked("Укажите личный Telegram User ID")
    dp = Dispatcher(disable_fsm=True)
    lock = asyncio.Lock()

    async def handle(
        bot: Bot, update: Update, action: str, text: str = "", query: CallbackQuery | None = None
    ) -> None:
        async with lock:
            now = int(clock())
            with db:
                db.execute("DELETE FROM telegram_updates WHERE received<?", (now - 172800,))
                if not db.execute(
                    "INSERT OR IGNORE INTO telegram_updates VALUES(?,?)", (update.update_id, now)
                ).rowcount:
                    return
                db.execute("INSERT OR IGNORE INTO telegram_panel(owner) VALUES(?)", (owner,))
                view = session(db, owner)
                if query and view["message"] != query.message.message_id:
                    return
                db.execute(
                    "UPDATE telegram_panel SET action=NULL,expires=0 WHERE owner=?", (owner,)
                )
            try:
                try:
                    if action:
                        screen = route(db, cfg, action, now)
                    elif view["action"] and view["expires"] > now:
                        screen = submit(db, cfg, view["action"], text, now)
                    else:
                        screen = route(db, cfg, "home", now)
                finally:
                    if query and not defer_panel(db, now):
                        try:
                            await bot.answer_callback_query(query.id)
                        except TelegramRetryAfter as exc:
                            pause_telegram(db, now, exc.retry_after)
                        except (TelegramAPIError, TimeoutError):
                            pass  # Просроченный индикатор не отменяет аварийную остановку.
                await render(db, effective(db, cfg), bot, owner, screen, now)
            except (Blocked, ValueError, KeyError, IndexError) as exc:
                message = str(exc) if isinstance(exc, Blocked) else "Обновите меню и повторите ввод"
                screen = Screen(message)
                # Повтор нужен при ошибке ввода. Старая кнопка могла потерять силу
                # сразу или во время набора текста, пока работал другой обработчик.
                if not action and view["action"] and view["expires"] > now:
                    try:
                        current = prompt(db, view["action"])
                    except (Blocked, ValueError, KeyError, IndexError):
                        pass
                    else:
                        screen.back = current.back
                        screen.rows = [[("Повторить ввод", "ask:" + view["action"])]]
                try:
                    await render(db, cfg, bot, owner, screen, now)
                except TelegramRetryAfter as exc:
                    pause_telegram(db, now, exc.retry_after)
                    defer_panel(db, now)
                except (TelegramAPIError, TimeoutError) as transport:
                    error(db, "Telegram", transport, now)
            except TelegramRetryAfter as exc:
                pause_telegram(db, now, exc.retry_after)
                defer_panel(db, now)
            except Exception as exc:
                error(db, "Telegram", exc, now)

    @dp.message()
    async def incoming(message: Message, bot: Bot, event_update: Update) -> None:
        if (
            message.chat.type != "private"
            or message.chat.id != owner
            or not message.from_user
            or message.from_user.id != owner
            or message.from_user.is_bot
            or message.sender_chat
            or message.forward_origin
            or not message.text
        ):
            return
        text = message.text.strip()
        action = {
            "/start": "home",
            "/menu": "home",
            "/cancel": "home",
            "/stop": "stop",
            "/status": "summary",
        }.get(text, "home" if text.startswith("/") else "")
        await handle(bot, event_update, action, text)

    @dp.callback_query()
    async def pressed(query: CallbackQuery, bot: Bot, event_update: Update) -> None:
        msg = query.message
        if (
            query.from_user.id != owner
            or query.from_user.is_bot
            or not isinstance(msg, Message)
            or msg.chat.type != "private"
            or msg.chat.id != owner
            or not msg.from_user
            or msg.from_user.id != bot.id
            or not query.data
            or len(query.data.encode()) > 64
        ):
            return
        await handle(bot, event_update, query.data, query=query)

    return dp
