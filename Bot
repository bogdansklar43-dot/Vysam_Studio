"""
Telegram-бот продажи игры за Telegram Stars (XTR).
aiogram 3.x + aiosqlite. Запуск: python bot.py
После оплаты выдаёт пользователю персональный ключ активации.
"""
import asyncio
import html
import logging
import os
import secrets
import string
import tempfile
from datetime import datetime, timezone

import aiosqlite
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)
from dotenv import load_dotenv

load_dotenv()

# ============================== НАСТРОЙКИ ==============================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
GAME_NAME = os.getenv("GAME_NAME", "Моя игра")
DEMO_URL = os.getenv("DEMO_URL", "https://example.com/demo")
SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "your_username")  # без @
PRICE_STARS = int(os.getenv("PRICE_STARS", "20"))
DB_PATH = os.getenv("DB_PATH", "purchases.db")
PORT = int(os.getenv("PORT", "8080"))  # для health-check на Render/Koyeb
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
        await db.commit()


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
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎮 Скачать бесплатную демо-версию", url=DEMO_URL)],
        [InlineKeyboardButton(text=f"⭐️ Купить полную версию ({PRICE_STARS} ⭐️)", callback_data="buy")],
        [InlineKeyboardButton(text="🔑 Мой статус / Ключ", callback_data="status")],
        [InlineKeyboardButton(text="💬 Поддержка", url=f"https://t.me/{SUPPORT_USERNAME}")],
    ])


def menu_text() -> str:
    return (
        f"👋 Добро пожаловать!\n\n"
        f"Это бот игры <b>{html.escape(GAME_NAME)}</b>.\n"
        f"Скачайте бесплатное демо или получите полную версию с персональным "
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
async def start_deeplink(message: Message, command: CommandObject) -> None:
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
async def start(message: Message) -> None:
    await message.answer(menu_text(), reply_markup=main_menu())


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
async def paysupport(message: Message) -> None:
    await message.answer(
        f"По вопросам оплаты и возвратов пишите: @{SUPPORT_USERNAME}\n"
        f"Укажите ваш Telegram ID: <code>{message.from_user.id}</code>"
    )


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


# ============================ HEALTH-СЕРВЕР =============================
async def start_health_server() -> web.AppRunner:
    app = web.Application()

    async def ok(_: web.Request) -> web.Response:
        return web.Response(text="ok")

    app.router.add_get("/", ok)
    app.router.add_get("/health", ok)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("Health-сервер запущен на порту %s", PORT)
    return runner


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

    runner = await start_health_server()
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
