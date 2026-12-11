"""
Telegram-бот продажи игры за Telegram Stars (XTR).
aiogram 3.x + aiosqlite. Запуск: python bot.py
После оплаты выдаёт пользователю персональный ключ активации.
"""
import asyncio
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import string
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl

import aiosqlite
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    WebAppInfo,
)
from dotenv import load_dotenv

load_dotenv()

# ============================== НАСТРОЙКИ ==============================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
GAME_NAME = os.getenv("GAME_NAME", "MIRRORBRAIN")
DEMO_URL = os.getenv("DEMO_URL", "https://example.com/demo")
SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "your_username")  # без @
PRICE_STARS = int(os.getenv("PRICE_STARS", "20"))
DB_PATH = os.getenv("DB_PATH", "purchases.db")
PORT = int(os.getenv("PORT", "8080"))  # для health-check на Render/Koyeb
SHOP_URL = os.getenv("SHOP_URL", "")  # https-адрес, где открывается этот сервер (index.html)
CORS_ORIGIN = os.getenv("CORS_ORIGIN", "*")  # если index.html лежит на другом домене
INDEX_PATH = Path(__file__).with_name("index.html")
# Дата и время релиза (по Москве). Можно поменять в .env: RELEASE_AT=2026-12-27T13:00:00+03:00
RELEASE_AT = datetime.fromisoformat(os.getenv("RELEASE_AT", "2026-12-27T13:00:00+03:00"))
BUG_LIMIT_PER_HOUR = 5  # сколько баг-репортов можно отправить за час с одного аккаунта/IP
# ========================================================================

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bot")

router = Router()
admin_router = Router()
admin_router.message.filter(F.from_user.id == ADMIN_ID)


# ================================ БД ===================================
async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS purchases (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                purchased_at TEXT NOT NULL,
                stars INTEGER NOT NULL,
                license_key TEXT NOT NULL UNIQUE,
                charge_id TEXT NOT NULL UNIQUE
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS subscribers (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                subscribed_at TEXT NOT NULL,
                notified INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS bug_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                contact TEXT,
                client_info TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS support_threads (
                admin_msg_id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL
            )
            """
        )
        await db.commit()


def released() -> bool:
    return datetime.now(timezone.utc) >= RELEASE_AT


async def get_purchase(user_id: int) -> aiosqlite.Row | None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM purchases WHERE user_id = ?", (user_id,))
        return await cur.fetchone()


async def add_purchase(user_id: int, username: str | None, full_name: str,
                       stars: int, license_key: str, charge_id: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO purchases (user_id, username, full_name, purchased_at, stars, license_key, charge_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, username, full_name, datetime.now(timezone.utc).isoformat(timespec="seconds"),
             stars, license_key, charge_id),
        )
        await db.commit()


async def get_stats() -> tuple[int, int]:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*), COALESCE(SUM(stars), 0) FROM purchases")
        row = await cur.fetchone()
        return int(row[0]), int(row[1])


async def list_purchases() -> list[aiosqlite.Row]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM purchases ORDER BY purchased_at")
        return await cur.fetchall()


async def is_subscribed(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT 1 FROM subscribers WHERE user_id = ?", (user_id,))
        return await cur.fetchone() is not None


async def set_subscribed(user_id: int, username: str | None, full_name: str, on: bool) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        if on:
            await db.execute(
                "INSERT OR IGNORE INTO subscribers (user_id, username, full_name, subscribed_at) "
                "VALUES (?, ?, ?, ?)",
                (user_id, username, full_name, datetime.now(timezone.utc).isoformat(timespec="seconds")),
            )
        else:
            await db.execute("DELETE FROM subscribers WHERE user_id = ?", (user_id,))
        await db.commit()


async def pending_subscribers() -> list[int]:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT user_id FROM subscribers WHERE notified = 0")
        return [r[0] for r in await cur.fetchall()]


async def mark_notified(user_id: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE subscribers SET notified = 1 WHERE user_id = ?", (user_id,))
        await db.commit()


async def count_subscribers() -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM subscribers")
        return int((await cur.fetchone())[0])


async def add_bug(user_id: int | None, username: str | None, title: str, body: str,
                  contact: str, client_info: str) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO bug_reports (user_id, username, title, body, contact, client_info, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, username, title, body, contact, client_info,
             datetime.now(timezone.utc).isoformat(timespec="seconds")),
        )
        await db.commit()
        return int(cur.lastrowid)


async def save_thread(admin_msg_id: int, user_id: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR REPLACE INTO support_threads (admin_msg_id, user_id) VALUES (?, ?)",
                         (admin_msg_id, user_id))
        await db.commit()


async def get_thread_user(admin_msg_id: int) -> int | None:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT user_id FROM support_threads WHERE admin_msg_id = ?", (admin_msg_id,))
        row = await cur.fetchone()
        return int(row[0]) if row else None


async def last_bugs(limit: int = 10) -> list[aiosqlite.Row]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM bug_reports ORDER BY id DESC LIMIT ?", (limit,))
        return await cur.fetchall()


async def merge_backup(path: str) -> int:
    """Добавляет покупки из файла бэкапа в текущую БД (существующие не трогает)."""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM purchases")
        before = (await cur.fetchone())[0]
        await db.execute("ATTACH DATABASE ? AS old", (path,))
        await db.execute(
            "INSERT OR IGNORE INTO purchases "
            "(user_id, username, full_name, purchased_at, stars, license_key, charge_id) "
            "SELECT user_id, username, full_name, purchased_at, stars, license_key, charge_id "
            "FROM old.purchases"
        )
        try:  # подписчиков на релиз тоже возвращаем (в старых бэкапах таблицы может не быть)
            await db.execute(
                "INSERT OR IGNORE INTO subscribers (user_id, username, full_name, subscribed_at, notified) "
                "SELECT user_id, username, full_name, subscribed_at, notified FROM old.subscribers"
            )
        except aiosqlite.Error:
            pass
        await db.commit()
        await db.execute("DETACH DATABASE old")
        cur = await db.execute("SELECT COUNT(*) FROM purchases")
        after = (await cur.fetchone())[0]
    return after - before


async def send_backup(bot: Bot, reason: str) -> None:
    """Отправляет файл БД админу в личку: Telegram хранит его вечно, это резервная копия."""
    try:
        await bot.send_document(
            ADMIN_ID,
            FSInputFile(DB_PATH, filename="purchases.db"),
            caption=(f"💾 Бэкап базы ({reason}).\n"
                     f"Для восстановления отправьте этот файл боту с подписью /restore"),
        )
    except Exception as e:  # noqa: BLE001
        log.error("Не удалось отправить бэкап: %s", e)


# ============================== ХЕЛПЕРЫ ================================
PAY_WARNING = (
    "⚠️ <b>Важно:</b> если вы уже покупали игру, а бот снова просит оплату, "
    "<b>НЕ платите повторно</b>. Напишите в поддержку: /paysupport"
)


def generate_key() -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(4))


def main_menu() -> InlineKeyboardMarkup:
    shop = ([[InlineKeyboardButton(text="🛍 Открыть магазин", web_app=WebAppInfo(url=SHOP_URL))]]
            if SHOP_URL.startswith("https://") else [])
    if released():
        buy_row = [[InlineKeyboardButton(text=f"⭐️ Купить полную версию ({PRICE_STARS} ⭐️)", callback_data="buy")]]
    else:
        buy_row = [[InlineKeyboardButton(text="🔔 Сообщить мне о выходе", callback_data="notify")]]
    return InlineKeyboardMarkup(inline_keyboard=[
        *shop,
        *buy_row,
        [InlineKeyboardButton(text="🔑 Мой статус / Ключ", callback_data="status")],
        [InlineKeyboardButton(text="💬 Поддержка / сообщить о баге", callback_data="support")],
    ])


def release_text() -> str:
    msk = RELEASE_AT.astimezone(timezone(timedelta(hours=3)))
    return msk.strftime("%d.%m.%Y в %H:%M по МСК")


def menu_text() -> str:
    if not released():
        return (
            f"👋 Добро пожаловать!\n\n"
            f"Это бот игры <b>{html.escape(GAME_NAME)}</b>.\n"
            f"Выход: <b>{release_text()}</b>.\n"
            f"Нажмите «Сообщить мне о выходе» — и я напишу, как только игра появится."
        )
    return (
        f"👋 Добро пожаловать!\n\n"
        f"Это бот игры <b>{html.escape(GAME_NAME)}</b>.\n"
        f"Получите полную версию с персональным "
        f"ключом активации за <b>{PRICE_STARS} ⭐️</b>."
    )


def purchase_text(row: aiosqlite.Row) -> str:
    return (
        f"✅ <b>Полная версия «{html.escape(GAME_NAME)}» куплена</b>\n\n"
        f"🔑 Ваш ключ активации:\n<code>{row['license_key']}</code>\n\n"
        f"📅 Дата покупки: {row['purchased_at'].replace('T', ' ')} UTC\n\n"
        f"Сохраните ключ. Его всегда можно посмотреть в разделе «Мой статус / Ключ»."
    )


async def send_invoice(message: Message) -> None:
    if not released():
        await message.answer(
            f"⏳ Продажа начнётся {release_text()}.\nНажмите «Сообщить мне о выходе» — напишу сразу.",
            reply_markup=main_menu(),
        )
        return
    await message.answer(PAY_WARNING)
    await message.answer_invoice(
        title=f"{GAME_NAME} — полная версия",
        description="Полная версия игры и персональный ключ активации.",
        payload=f"full_access:{message.chat.id}",
        provider_token="",  # для Telegram Stars всегда пустой
        currency="XTR",
        prices=[LabeledPrice(label="Полная версия", amount=PRICE_STARS)],
    )


# ============================ ПОЛЬЗОВАТЕЛЬСКИЕ ==========================
@router.message(CommandStart(deep_link=True))
async def start_deeplink(message: Message, command: CommandObject, state: FSMContext) -> None:
    await state.clear()
    if command.args == "support":
        await begin_support(message, state)
        return
    if command.args == "notify":
        u = message.from_user
        await set_subscribed(u.id, u.username, u.full_name, True)
        await message.answer(
            f"🔔 Готово! Я напишу вам, когда <b>{html.escape(GAME_NAME)}</b> выйдет "
            f"({release_text()}).",
            reply_markup=main_menu(),
        )
        return
    if command.args == "buy_from_site":
        if await get_purchase(message.from_user.id):
            await message.answer("Вы уже приобрели полную версию 🎉")
            await show_status(message, message.from_user.id)
            return
        await message.answer("👋 Вы пришли с сайта. Оформите покупку ниже — это займёт несколько секунд.")
        await send_invoice(message)
        return
    await message.answer(menu_text(), reply_markup=main_menu())


@router.message(CommandStart())
async def start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(menu_text(), reply_markup=main_menu())


@router.callback_query(F.data == "notify")
async def cb_notify(call: CallbackQuery) -> None:
    u = call.from_user
    await set_subscribed(u.id, u.username, u.full_name, True)
    await call.answer("Готово! Напишу, когда игра выйдет 🔔", show_alert=True)


@router.callback_query(F.data == "buy")
async def cb_buy(call: CallbackQuery) -> None:
    await call.answer()
    if await get_purchase(call.from_user.id):
        await call.message.answer("Вы уже приобрели полную версию 🎉 Нажмите «Мой статус / Ключ».")
        return
    await send_invoice(call.message)


async def show_status(message: Message, user_id: int) -> None:
    row = await get_purchase(user_id)
    if not row:
        await message.answer(
            "У вас пока нет полной версии.\nНажмите «Купить», чтобы получить ключ активации.",
            reply_markup=main_menu(),
        )
        return
    await message.answer(purchase_text(row))


@router.callback_query(F.data == "status")
async def cb_status(call: CallbackQuery) -> None:
    await call.answer()
    await show_status(call.message, call.from_user.id)


@router.message(Command("paysupport"))
async def paysupport(message: Message, state: FSMContext) -> None:
    await begin_support(message, state)


# ============================== ПОДДЕРЖКА (в чате) ======================
class SupportState(StatesGroup):
    waiting = State()


SUPPORT_PROMPT = (
    "💬 <b>Поддержка</b>\n\n"
    "Опишите проблему или баг одним сообщением: что делали и что пошло не так. "
    "Можно приложить скриншот или видео.\n\n"
    "Отмена — /cancel"
)


async def begin_support(message: Message, state: FSMContext) -> None:
    await state.set_state(SupportState.waiting)
    await message.answer(SUPPORT_PROMPT)


@router.callback_query(F.data == "support")
async def cb_support(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    await begin_support(call.message, state)


@router.message(Command("support"))
async def cmd_support(message: Message, state: FSMContext) -> None:
    await begin_support(message, state)


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    if await state.get_state():
        await state.clear()
        await message.answer("Отменено.", reply_markup=main_menu())


@router.message(SupportState.waiting)
async def support_submit(message: Message, state: FSMContext, bot: Bot) -> None:
    u = message.from_user
    if not _rate_ok(f"u{u.id}"):
        await state.clear()
        await message.answer("Слишком много обращений за последний час. Попробуйте чуть позже.")
        return
    text = (message.text or message.caption or "").strip()
    title = (text.splitlines()[0][:100] if text else "Вложение без текста")
    bug_id = await add_bug(u.id, u.username, title, text[:2000] or "[вложение]", "", "telegram")
    who = f"@{u.username}" if u.username else u.full_name
    try:
        head = await bot.send_message(
            ADMIN_ID,
            f"🐞 <b>Обращение #{bug_id}</b> от {html.escape(who)} (ID <code>{u.id}</code>)\n"
            f"Чтобы ответить, сделайте «Ответить» на это или следующее сообщение.",
        )
        copy = await message.copy_to(ADMIN_ID)
        await save_thread(head.message_id, u.id)
        await save_thread(copy.message_id, u.id)
    except TelegramAPIError as e:
        log.error("Не удалось передать обращение админу: %s", e)
        await state.clear()
        await message.answer("❌ Не получилось отправить. Попробуйте ещё раз немного позже.")
        return
    await state.clear()
    await message.answer("✅ Спасибо! Сообщение передано разработчику. Ответ придёт сюда, в чат.",
                         reply_markup=main_menu())


# ================================ ОПЛАТА ================================
@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery) -> None:
    if await get_purchase(query.from_user.id):
        await query.answer(ok=False,
                           error_message="Вы уже приобрели полную версию. Повторная оплата не нужна.")
        return
    await query.answer(ok=True)


@router.message(F.successful_payment)
async def successful_payment(message: Message, bot: Bot) -> None:
    sp = message.successful_payment
    user = message.from_user

    if await get_purchase(user.id):
        await show_status(message, user.id)
        return

    # 1) запись в БД + генерация ключа
    license_key = generate_key()
    await add_purchase(
        user_id=user.id,
        username=user.username,
        full_name=user.full_name,
        stars=sp.total_amount,
        license_key=license_key,
        charge_id=sp.telegram_payment_charge_id,
    )

    # 2) ключ пользователю
    row = await get_purchase(user.id)
    await message.answer(purchase_text(row))

    # 3) уведомление админу
    count, total = await get_stats()
    uname = f"@{user.username}" if user.username else "без username"
    try:
        await bot.send_message(
            ADMIN_ID,
            f"💰 <b>Новая покупка!</b>\n\n"
            f"Покупатель: {html.escape(user.full_name)} ({uname})\n"
            f"ID: <code>{user.id}</code>\n"
            f"Сумма: {sp.total_amount} ⭐️\n"
            f"Ключ: <code>{license_key}</code>\n"
            f"Charge ID: <code>{html.escape(sp.telegram_payment_charge_id)}</code>\n\n"
            f"Всего покупок: {count} | Всего звёзд: {total} ⭐️"
        )
    except TelegramAPIError as e:
        log.error("Не удалось уведомить админа: %s", e)

    # 4) резервная копия базы админу
    await send_backup(bot, "новая покупка")


# ============================== АДМИН-КОМАНДЫ ===========================
@admin_router.message(Command("stats"))
async def admin_stats(message: Message) -> None:
    count, total = await get_stats()
    await message.answer(f"📊 <b>Статистика</b>\n\nПокупок: {count}\nЗаработано: {total} ⭐️")


@admin_router.message(Command("bugs"))
async def admin_bugs(message: Message) -> None:
    rows = await last_bugs(10)
    if not rows:
        await message.answer("Баг-репортов пока нет.")
        return
    parts = []
    for r in rows:
        who = f"@{r['username']}" if r["username"] else (str(r["user_id"]) if r["user_id"] else "аноним")
        parts.append(f"<b>#{r['id']}</b> {html.escape(r['title'])} — {html.escape(who)} ({r['created_at']} UTC)")
    await message.answer("🐞 <b>Последние баги</b>\n\n" + "\n".join(parts))


@admin_router.message(Command("subs"))
async def admin_subs(message: Message) -> None:
    await message.answer(f"🔔 Подписано на уведомление о выходе: {await count_subscribers()}")


@admin_router.message(Command("gifts"))
async def admin_gifts(message: Message, bot: Bot) -> None:
    try:
        gifts = await bot.get_available_gifts()
    except TelegramAPIError as e:
        await message.answer(f"Ошибка получения подарков: {html.escape(str(e))}")
        return
    if not gifts.gifts:
        await message.answer("Доступных подарков нет.")
        return

    lines = []
    for g in gifts.gifts:
        extra = ""
        if g.remaining_count is not None and g.total_count is not None:
            extra = f" | осталось {g.remaining_count}/{g.total_count}"
        lines.append(f"🎁 <code>{g.id}</code> — {g.star_count} ⭐️{extra}")

    chunk = "🎁 <b>Доступные подарки</b> (нажмите на ID, чтобы скопировать):\n\n"
    for line in lines:
        if len(chunk) + len(line) + 1 > 3800:
            await message.answer(chunk)
            chunk = ""
        chunk += line + "\n"
    if chunk:
        await message.answer(chunk + "\nОтправка: <code>/send_gift ID</code>")


@admin_router.message(Command("send_gift"))
async def admin_send_gift(message: Message, command: CommandObject, bot: Bot) -> None:
    gift_id = (command.args or "").strip()
    if not gift_id:
        await message.answer("Использование: <code>/send_gift &lt;gift_id&gt;</code>")
        return
    try:
        await bot.send_gift(gift_id=gift_id, user_id=ADMIN_ID, text="Подарок от вашего бота 🎁")
        await message.answer("✅ Подарок отправлен на ваш аккаунт.")
    except TelegramAPIError as e:
        await message.answer(
            f"❌ Не удалось отправить подарок: {html.escape(str(e))}\n"
            f"Проверьте, что на балансе бота достаточно звёзд."
        )


@admin_router.message(Command("paid"))
async def admin_paid(message: Message) -> None:
    rows = await list_purchases()
    if not rows:
        await message.answer("Список оплативших пуст.")
        return
    chunk = f"👥 <b>Оплатившие ({len(rows)})</b>\n\n"
    for r in rows:
        uname = f"@{r['username']}" if r["username"] else "—"
        line = f"<code>{r['user_id']}</code> {html.escape(uname)} | {r['purchased_at'][:10]} | {r['stars']} ⭐️\n"
        if len(chunk) + len(line) > 3800:
            await message.answer(chunk)
            chunk = ""
        chunk += line
    if chunk:
        await message.answer(chunk)


@admin_router.message(Command("backup"))
async def admin_backup(message: Message, bot: Bot) -> None:
    await send_backup(bot, "по запросу")


@admin_router.message(Command("addpaid"))
async def admin_addpaid(message: Message, command: CommandObject) -> None:
    parts = (command.args or "").split()
    if not parts or not parts[0].isdigit():
        await message.answer("Использование: <code>/addpaid &lt;user_id&gt; [ключ]</code>")
        return
    user_id = int(parts[0])
    key = parts[1] if len(parts) > 1 else generate_key()
    if await get_purchase(user_id):
        await message.answer("Этот пользователь уже в списке оплативших.")
        return
    try:
        await add_purchase(user_id, None, "", PRICE_STARS, key, f"manual-{user_id}")
    except aiosqlite.IntegrityError:
        await message.answer("❌ Такой ключ уже существует, укажите другой.")
        return
    await message.answer(f"✅ Пользователь <code>{user_id}</code> добавлен. Ключ: <code>{key}</code>")


@admin_router.message(F.document, F.caption.startswith("/restore"))
async def admin_restore(message: Message, bot: Bot) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "backup.db")
        try:
            await bot.download(message.document, destination=path)
            added = await merge_backup(path)
        except Exception as e:  # noqa: BLE001
            await message.answer(f"❌ Не удалось восстановить: {html.escape(str(e))}")
            return
    count, total = await get_stats()
    await message.answer(f"✅ Восстановлено записей: {added}\nВсего покупок: {count} | {total} ⭐️")


@admin_router.message(F.reply_to_message)
async def admin_reply(message: Message, bot: Bot) -> None:
    """Ответ админа реплаем на обращение уходит пользователю."""
    if message.text and message.text.startswith("/"):
        return
    uid = await get_thread_user(message.reply_to_message.message_id)
    if not uid:
        return
    try:
        if message.text:
            await bot.send_message(uid, f"💬 <b>Ответ поддержки</b>\n\n{html.escape(message.text)}")
        else:
            await bot.send_message(uid, "💬 <b>Ответ поддержки</b>")
            await message.copy_to(uid)
        await message.answer("✅ Отправлено пользователю.")
    except TelegramAPIError as e:
        await message.answer(f"❌ Не доставлено: {html.escape(str(e))}")


# ======================= САЙТ-МАГАЗИН + API (Mini App) ==================
def verify_init_data(init_data: str, max_age: int = 86400) -> dict | None:
    """Проверка подписи Telegram Mini App. Возвращает данные пользователя или None."""
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        got_hash = pairs.pop("hash", "")
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, got_hash):
            return None
        if time.time() - int(pairs.get("auth_date", "0")) > max_age:
            return None
        return json.loads(pairs["user"])
    except Exception:  # noqa: BLE001
        return None


async def _auth(request: web.Request) -> dict:
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001
        data = {}
    user = verify_init_data(str(data.get("initData", "")))
    if not user:
        raise web.HTTPUnauthorized(text="bad initData")
    return user


def _purchase_json(row: aiosqlite.Row | None) -> dict:
    if not row:
        return {"purchased": False}
    return {"purchased": True, "key": row["license_key"],
            "date": row["purchased_at"].replace("T", " ") + " UTC"}


async def api_config(request: web.Request) -> web.Response:
    return web.json_response({
        "game": GAME_NAME, "price": PRICE_STARS, "demo": DEMO_URL,
        "support": SUPPORT_USERNAME, "bot": request.app["bot_username"],
        "release_ts": int(RELEASE_AT.timestamp() * 1000),
        "server_ts": int(time.time() * 1000),
        "released": released(),
    })


async def api_notify(request: web.Request) -> web.Response:
    """Подписка на сообщение о выходе. on=true/false — включить/выключить, без on — просто статус."""
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001
        data = {}
    user = verify_init_data(str(data.get("initData", "")))
    if not user:
        raise web.HTTPUnauthorized(text="bad initData")
    if "on" in data:
        await set_subscribed(user["id"], user.get("username"),
                             " ".join(filter(None, [user.get("first_name"), user.get("last_name")])),
                             bool(data["on"]))
    return web.json_response({"subscribed": await is_subscribed(user["id"])})


_bug_log: dict[str, list[float]] = {}


def _rate_ok(key: str) -> bool:
    now = time.time()
    hits = [t for t in _bug_log.get(key, []) if now - t < 3600]
    if len(hits) >= BUG_LIMIT_PER_HOUR:
        _bug_log[key] = hits
        return False
    hits.append(now)
    _bug_log[key] = hits
    return True



async def api_status(request: web.Request) -> web.Response:
    user = await _auth(request)
    return web.json_response(_purchase_json(await get_purchase(user["id"])))


async def api_invoice(request: web.Request) -> web.Response:
    user = await _auth(request)
    row = await get_purchase(user["id"])
    if row:
        return web.json_response(_purchase_json(row))
    if not released() and user["id"] != ADMIN_ID:  # до релиза покупка закрыта (админ может тестировать)
        raise web.HTTPForbidden(text="not released")
    link = await request.app["bot"].create_invoice_link(
        title=f"{GAME_NAME} — полная версия",
        description="Полная версия игры и персональный ключ активации.",
        payload=f"full_access:{user['id']}",
        provider_token="",  # для Telegram Stars всегда пустой
        currency="XTR",
        prices=[LabeledPrice(label="Полная версия", amount=PRICE_STARS)],
    )
    return web.json_response({"purchased": False, "link": link})


@web.middleware
async def cors_middleware(request: web.Request, handler):
    resp = web.Response() if request.method == "OPTIONS" else await handler(request)
    resp.headers["Access-Control-Allow-Origin"] = CORS_ORIGIN
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


async def start_web_server(bot: Bot, bot_username: str) -> web.AppRunner:
    app = web.Application(middlewares=[cors_middleware])
    app["bot"], app["bot_username"] = bot, bot_username

    async def health(_: web.Request) -> web.Response:
        return web.Response(text="ok")

    async def index(_: web.Request) -> web.StreamResponse:
        if INDEX_PATH.exists():
            return web.FileResponse(INDEX_PATH)
        return web.Response(text="ok")

    app.router.add_get("/", index)
    app.router.add_get("/health", health)
    app.router.add_get("/api/config", api_config)
    app.router.add_route("OPTIONS", "/api/{tail:.*}", health)
    app.router.add_post("/api/status", api_status)
    app.router.add_post("/api/invoice", api_invoice)
    app.router.add_post("/api/notify", api_notify)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("Сайт-магазин и API запущены на порту %s", PORT)
    return runner


# ====================== УВЕДОМЛЕНИЕ О ВЫХОДЕ ===========================
async def release_notifier(bot: Bot) -> None:
    """Ждёт момента релиза и один раз пишет всем, кто нажал «Сообщить мне о выходе»."""
    while not released():
        left = (RELEASE_AT - datetime.now(timezone.utc)).total_seconds()
        await asyncio.sleep(max(1.0, min(left, 3600)))

    text = (
        f"🎉 <b>{html.escape(GAME_NAME)}</b> вышла!\n\n"
        f"Заходите в магазин — полная версия уже доступна."
    )
    if SHOP_URL.startswith("https://"):
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🛍 Открыть магазин", web_app=WebAppInfo(url=SHOP_URL))]])
    else:
        kb = main_menu()

    sent = failed = 0
    for uid in await pending_subscribers():
        for attempt in range(2):
            try:
                await bot.send_message(uid, text, reply_markup=kb)
                sent += 1
                break
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
                continue
            except (TelegramForbiddenError, TelegramAPIError):
                failed += 1  # пользователь заблокировал бота и т.п.
                break
        await mark_notified(uid)
        await asyncio.sleep(0.05)  # лимит Telegram ~30 сообщений в секунду
    log.info("Уведомления о релизе: отправлено %s, не доставлено %s", sent, failed)
    try:
        await bot.send_message(ADMIN_ID, f"🔔 Рассылка о выходе: доставлено {sent}, не доставлено {failed}.")
    except TelegramAPIError:
        pass


# ================================ MAIN ==================================
async def main() -> None:
    if not BOT_TOKEN or not ADMIN_ID:
        raise SystemExit("Заполните BOT_TOKEN и ADMIN_ID в .env")

    await init_db()
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(admin_router)
    dp.include_router(router)

    count, _ = await get_stats()
    if count == 0:
        try:
            await bot.send_message(
                ADMIN_ID,
                "ℹ️ База покупок пуста (первый запуск или сброс диска).\n"
                "Если это сброс, отправьте боту последний файл purchases.db с подписью /restore.",
            )
        except TelegramAPIError:
            pass

    me = await bot.get_me()
    runner = await start_web_server(bot, me.username or "")
    notifier = asyncio.create_task(release_notifier(bot))
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        notifier.cancel()
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
