"""
╔══════════════════════════════════════════════════════════════╗
║               TELEGRAM SUPPORT BOT                           ║
║  Бот техподдержки с системой тикетов и оценками             ║
║  Python 3.11+ | python-telegram-bot 20.x                    ║
╚══════════════════════════════════════════════════════════════╝

Установка : pip install -r requirements.txt
Запуск    : python support_bot.py
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import sys
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ══════════════════════════════════════════════════════════════════════════════
# КОНФИГУРАЦИЯ
# ══════════════════════════════════════════════════════════════════════════════

load_dotenv(Path(__file__).parent / ".env")

BOT_TOKEN: str = os.getenv("BOT_TOKEN", "")

# Главный администратор — всегда имеет права оператора
ADMIN_ID: int = 6909592339

# Дополнительные операторы (можно добавлять сколько угодно)
EXTRA_OPERATORS: list[int] = []

# Итоговый список всех операторов (admin + дополнительные)
OPERATOR_IDS: list[int] = list({ADMIN_ID, *EXTRA_OPERATORS})

DATA_FILE: str = "bot_data.json"

if not BOT_TOKEN:
    print("=" * 60)
    print("❌  ОШИБКА: BOT_TOKEN не задан!")
    print()
    print("   Создайте файл .env и добавьте строку:")
    print("   BOT_TOKEN=ваш_токен_от_BotFather")
    print()
    print("   Получить токен: https://t.me/BotFather")
    print("=" * 60)
    sys.exit(1)

# ══════════════════════════════════════════════════════════════════════════════
# ЛОГИРОВАНИЕ
# ══════════════════════════════════════════════════════════════════════════════

logging.basicConfig(
    format="%(asctime)s | %(name)s | %(levelname)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("SupportBot")

# ══════════════════════════════════════════════════════════════════════════════
# FSM-СОСТОЯНИЯ
# ══════════════════════════════════════════════════════════════════════════════


class State(int, Enum):
    WAITING_PROBLEM = 1
    CHATTING = 2


# ══════════════════════════════════════════════════════════════════════════════
# МОДЕЛИ ДАННЫХ
# ══════════════════════════════════════════════════════════════════════════════


@dataclass
class Ticket:
    ticket_id: int
    user_id: int
    username: str
    problem: str
    operator_id: Optional[int] = None
    status: str = "open"          # open | in_progress | closed
    created_at: str = ""
    closed_at: str = ""
    rating: Optional[int] = None
    messages_count: int = 0

    def __post_init__(self) -> None:
        if not self.created_at:
            self.created_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class BotData:
    """In-memory хранилище с автосохранением в JSON."""

    def __init__(self, filepath: str = DATA_FILE) -> None:
        self.filepath = filepath
        self.tickets: dict[int, Ticket] = {}
        self.active_sessions: dict[int, int] = {}    # user_id   → ticket_id
        self.operator_sessions: dict[int, int] = {}  # operator_id → user_id
        self.ticket_counter: int = 0
        self.banned_users: set[int] = set()
        self._load()

    # ── persistence ───────────────────────────────────────────────────────────

    def _load(self) -> None:
        path = Path(self.filepath)
        if not path.exists():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.ticket_counter = raw.get("ticket_counter", 0)
            self.banned_users   = set(raw.get("banned_users", []))
            for tid_str, tdata in raw.get("tickets", {}).items():
                self.tickets[int(tid_str)] = Ticket(**tdata)
            logger.info("Данные загружены из %s", self.filepath)
        except Exception as exc:
            logger.error("Ошибка загрузки данных: %s", exc)

    def save(self) -> None:
        raw = {
            "ticket_counter": self.ticket_counter,
            "banned_users":   list(self.banned_users),
            "tickets":        {str(k): asdict(v) for k, v in self.tickets.items()},
        }
        Path(self.filepath).write_text(
            json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    # ── операции ─────────────────────────────────────────────────────────────

    def create_ticket(self, user_id: int, username: str, problem: str) -> Ticket:
        self.ticket_counter += 1
        t = Ticket(
            ticket_id=self.ticket_counter,
            user_id=user_id,
            username=username,
            problem=problem,
        )
        self.tickets[t.ticket_id] = t
        self.active_sessions[user_id] = t.ticket_id
        self.save()
        return t

    def close_ticket(self, ticket_id: int) -> Optional[Ticket]:
        t = self.tickets.get(ticket_id)
        if t:
            t.status    = "closed"
            t.closed_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self.active_sessions.pop(t.user_id, None)
            for op_id, uid in list(self.operator_sessions.items()):
                if uid == t.user_id:
                    del self.operator_sessions[op_id]
            self.save()
        return t

    def get_user_ticket(self, user_id: int) -> Optional[Ticket]:
        tid = self.active_sessions.get(user_id)
        return self.tickets.get(tid) if tid else None


# Глобальное хранилище
db = BotData()

# ══════════════════════════════════════════════════════════════════════════════
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ══════════════════════════════════════════════════════════════════════════════


def is_operator(user_id: int) -> bool:
    return user_id in OPERATOR_IDS


def is_admin(user_id: int) -> bool:
    """Проверка на главного администратора."""
    return user_id == ADMIN_ID


def get_username(update: Update) -> str:
    user = update.effective_user
    if user.username:
        return f"@{user.username}"
    return user.full_name or f"User#{user.id}"


async def notify_operators(
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Отправить уведомление всем операторам."""
    for op_id in OPERATOR_IDS:
        try:
            await context.bot.send_message(
                chat_id=op_id,
                text=text,
                reply_markup=reply_markup,
                parse_mode="HTML",
            )
        except Exception as exc:
            logger.warning("Не удалось уведомить оператора %s: %s", op_id, exc)


def stars(n: int) -> str:
    return "⭐" * n + "☆" * (5 - n)


def _operator_help_text() -> str:
    return (
        "🛠 <b>Команды оператора</b>\n\n"
        "/tickets — открытые тикеты\n"
        "/close — завершить текущий диалог\n"
        "/ban &lt;id&gt; — заблокировать пользователя\n"
        "/unban &lt;id&gt; — разблокировать пользователя\n"
        "/broadcast &lt;текст&gt; — рассылка всем пользователям\n"
        "/stats — статистика тикетов\n"
        "/help — эта справка"
    )


def _admin_extra_help() -> str:
    return (
        "\n\n👑 <b>Команды администратора</b>\n\n"
        "/addop &lt;id&gt; — добавить оператора\n"
        "/removeop &lt;id&gt; — удалить оператора\n"
        "/operators — список операторов"
    )


# ══════════════════════════════════════════════════════════════════════════════
# /start
# ══════════════════════════════════════════════════════════════════════════════


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user

    if user.id in db.banned_users:
        await update.message.reply_text("🚫 Вы заблокированы в системе поддержки.")
        return

    # ── Меню администратора ───────────────────────────────────────────────────
    if is_admin(user.id):
        await update.message.reply_text(
            f"👑 Привет, <b>Администратор {user.first_name}</b>!\n\n"
            f"{_operator_help_text()}{_admin_extra_help()}",
            parse_mode="HTML",
        )
        return

    # ── Меню оператора ────────────────────────────────────────────────────────
    if is_operator(user.id):
        await update.message.reply_text(
            f"👋 Привет, оператор <b>{user.first_name}</b>!\n\n"
            f"{_operator_help_text()}",
            parse_mode="HTML",
        )
        return

    # ── Меню пользователя ─────────────────────────────────────────────────────
    keyboard = [
        [InlineKeyboardButton("📝 Написать в поддержку", callback_data="new_ticket")],
        [InlineKeyboardButton("📊 Статус моего обращения", callback_data="my_status")],
    ]
    await update.message.reply_text(
        f"👋 Здравствуйте, <b>{user.first_name}</b>!\n\n"
        "Я бот техподдержки. Чем могу помочь?\n\n"
        "Выберите действие ниже 👇",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="HTML",
    )


# ══════════════════════════════════════════════════════════════════════════════
# /help
# ══════════════════════════════════════════════════════════════════════════════


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    if is_admin(uid):
        text = f"{_operator_help_text()}{_admin_extra_help()}"
    elif is_operator(uid):
        text = _operator_help_text()
    else:
        text = (
            "ℹ️ <b>Помощь</b>\n\n"
            "/start — главное меню\n"
            "/help — эта справка\n\n"
            "Нажмите /start и выберите нужное действие!"
        )
    await update.message.reply_text(text, parse_mode="HTML")


# ══════════════════════════════════════════════════════════════════════════════
# CALLBACK-ЗАПРОСЫ
# ══════════════════════════════════════════════════════════════════════════════


async def callback_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    query = update.callback_query
    await query.answer()
    data    = query.data
    user_id = query.from_user.id

    # ── Новый тикет ───────────────────────────────────────────────────────────
    if data == "new_ticket":
        if user_id in db.banned_users:
            await query.edit_message_text("🚫 Вы заблокированы в системе поддержки.")
            return

        existing = db.get_user_ticket(user_id)
        if existing:
            await query.edit_message_text(
                f"⏳ У вас уже есть открытое обращение <b>#{existing.ticket_id}</b>.\n"
                "Дождитесь ответа оператора или напишите сообщение прямо здесь.",
                parse_mode="HTML",
            )
            return

        await query.edit_message_text(
            "📝 <b>Опишите вашу проблему</b>\n\n"
            "Пожалуйста, расскажите максимально подробно:\n"
            "• Что произошло?\n"
            "• Когда это случилось?\n"
            "• Какие шаги вы уже предприняли?\n\n"
            "✏️ Напишите сообщение ниже 👇",
            parse_mode="HTML",
        )
        context.user_data["state"] = State.WAITING_PROBLEM
        return

    # ── Статус обращения ──────────────────────────────────────────────────────
    if data == "my_status":
        ticket = db.get_user_ticket(user_id)
        if ticket:
            status_emoji = {"open": "🟡", "in_progress": "🟢", "closed": "⚪"}
            status_text  = {
                "open":        "Ожидает оператора",
                "in_progress": "В работе",
                "closed":      "Закрыт",
            }
            await query.edit_message_text(
                f"📊 <b>Ваше обращение #{ticket.ticket_id}</b>\n\n"
                f"Статус: {status_emoji.get(ticket.status, '❓')} "
                f"{status_text.get(ticket.status, ticket.status)}\n"
                f"Создано: {ticket.created_at}\n"
                f"Сообщений: {ticket.messages_count}",
                parse_mode="HTML",
            )
        else:
            user_tickets = [t for t in db.tickets.values() if t.user_id == user_id]
            if user_tickets:
                last = max(user_tickets, key=lambda t: t.ticket_id)
                await query.edit_message_text(
                    f"📊 Последнее обращение <b>#{last.ticket_id}</b> — "
                    f"{'закрыто ✅' if last.status == 'closed' else last.status}\n\n"
                    "Нажмите /start чтобы создать новое обращение.",
                    parse_mode="HTML",
                )
            else:
                await query.edit_message_text(
                    "У вас пока нет обращений.\n"
                    "Нажмите /start и выберите «Написать в поддержку»."
                )
        return

    # ── Назад в главное меню ──────────────────────────────────────────────────
    if data == "back_main":
        keyboard = [
            [InlineKeyboardButton("📝 Написать в поддержку", callback_data="new_ticket")],
            [InlineKeyboardButton("📊 Статус моего обращения", callback_data="my_status")],
        ]
        await query.edit_message_text(
            "🏠 <b>Главное меню</b>\n\nВыберите действие:",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="HTML",
        )
        return

    # ── Оператор принимает тикет ──────────────────────────────────────────────
    if data.startswith("take_"):
        if not is_operator(user_id):
            await query.answer("⛔ Только для операторов!", show_alert=True)
            return

        ticket_id = int(data.split("_")[1])
        ticket    = db.tickets.get(ticket_id)

        if not ticket:
            await query.edit_message_text("❌ Тикет не найден.")
            return
        if ticket.status == "closed":
            await query.edit_message_text("⚪ Тикет уже закрыт.")
            return
        if ticket.status == "in_progress" and ticket.operator_id != user_id:
            await query.edit_message_text("⚠️ Тикет уже взят другим оператором.")
            return

        ticket.status      = "in_progress"
        ticket.operator_id = user_id
        db.operator_sessions[user_id]        = ticket.user_id
        db.active_sessions[ticket.user_id]   = ticket.ticket_id
        db.save()

        await query.edit_message_text(
            f"✅ Вы приняли тикет <b>#{ticket.ticket_id}</b>\n"
            f"👤 Пользователь: {ticket.username} (ID: <code>{ticket.user_id}</code>)\n"
            f"📝 Проблема: {ticket.problem}\n\n"
            "💬 Пишите — сообщения пересылаются пользователю.\n"
            "Завершить диалог: /close",
            parse_mode="HTML",
        )
        try:
            await context.bot.send_message(
                chat_id=ticket.user_id,
                text="✅ <b>Оператор подключился!</b>\n\n"
                     "Теперь вы общаетесь с оператором напрямую.\n"
                     "Пишите ваши сообщения прямо здесь 💬",
                parse_mode="HTML",
            )
        except Exception:
            pass
        return

    # ── Оценка работы оператора ───────────────────────────────────────────────
    if data.startswith("rate_"):
        parts     = data.split("_")
        ticket_id = int(parts[1])
        rating    = int(parts[2])
        ticket    = db.tickets.get(ticket_id)

        if ticket:
            ticket.rating = rating
            db.save()
            await query.edit_message_text(
                f"🙏 Спасибо за оценку! {stars(rating)}\n\n"
                "Будем стараться быть лучше! ❤️\n"
                "Нажмите /start для нового обращения.",
            )
            if ticket.operator_id:
                try:
                    await context.bot.send_message(
                        chat_id=ticket.operator_id,
                        text=f"📊 Тикет #{ticket.ticket_id} получил оценку: {stars(rating)}",
                    )
                except Exception:
                    pass
        return


# ══════════════════════════════════════════════════════════════════════════════
# ОБРАБОТКА СООБЩЕНИЙ
# ══════════════════════════════════════════════════════════════════════════════


async def _forward_to_user(
    context: ContextTypes.DEFAULT_TYPE,
    message,
    target_user_id: int,
    username_from: str,
) -> None:
    """Пересылает любой тип медиа пользователю от оператора."""
    if message.text:
        await context.bot.send_message(
            chat_id=target_user_id,
            text=f"👨‍💻 <b>Оператор:</b>\n{message.text}",
            parse_mode="HTML",
        )
    elif message.photo:
        await context.bot.send_photo(
            chat_id=target_user_id,
            photo=message.photo[-1].file_id,
            caption=f"👨‍💻 Оператор: {message.caption or ''}",
        )
    elif message.document:
        await context.bot.send_document(
            chat_id=target_user_id,
            document=message.document.file_id,
            caption=f"👨‍💻 Оператор: {message.caption or ''}",
        )
    elif message.sticker:
        await context.bot.send_sticker(
            chat_id=target_user_id,
            sticker=message.sticker.file_id,
        )
    elif message.voice:
        await context.bot.send_voice(
            chat_id=target_user_id,
            voice=message.voice.file_id,
            caption="👨‍💻 Голосовое от оператора",
        )
    elif message.video_note:
        await context.bot.send_video_note(
            chat_id=target_user_id,
            video_note=message.video_note.file_id,
        )
    else:
        await context.bot.send_message(
            chat_id=target_user_id,
            text="👨‍💻 Оператор отправил сообщение (формат не поддерживается).",
        )


async def _forward_to_operator(
    context: ContextTypes.DEFAULT_TYPE,
    message,
    operator_id: int,
    username_from: str,
    ticket_id: int,
) -> None:
    """Пересылает любой тип медиа оператору от пользователя."""
    tag = f"👤 <b>{username_from}</b> [#{ticket_id}]"
    if message.text:
        await context.bot.send_message(
            chat_id=operator_id,
            text=f"{tag}:\n{message.text}",
            parse_mode="HTML",
        )
    elif message.photo:
        await context.bot.send_photo(
            chat_id=operator_id,
            photo=message.photo[-1].file_id,
            caption=f"{username_from} [#{ticket_id}]: {message.caption or ''}",
        )
    elif message.document:
        await context.bot.send_document(
            chat_id=operator_id,
            document=message.document.file_id,
            caption=f"{username_from} [#{ticket_id}]: {message.caption or ''}",
        )
    elif message.sticker:
        await context.bot.send_sticker(
            chat_id=operator_id,
            sticker=message.sticker.file_id,
        )
        await context.bot.send_message(
            chat_id=operator_id,
            text=f"☝️ Стикер от {username_from} [#{ticket_id}]",
        )
    elif message.voice:
        await context.bot.send_voice(
            chat_id=operator_id,
            voice=message.voice.file_id,
            caption=f"👤 Голосовое от {username_from} [#{ticket_id}]",
        )
    elif message.video_note:
        await context.bot.send_video_note(
            chat_id=operator_id,
            video_note=message.video_note.file_id,
        )
        await context.bot.send_message(
            chat_id=operator_id,
            text=f"☝️ Кружочек от {username_from} [#{ticket_id}]",
        )
    else:
        await context.bot.send_message(
            chat_id=operator_id,
            text=f"{username_from} [#{ticket_id}]: [неподдерживаемый формат]",
        )


async def handle_user_message(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    user    = update.effective_user
    message = update.message

    if user.id in db.banned_users:
        await message.reply_text("🚫 Вы заблокированы.")
        return

    state = context.user_data.get("state")

    # ── Оператор / Администратор пишет пользователю ───────────────────────────
    if is_operator(user.id):
        target_user_id = db.operator_sessions.get(user.id)
        if not target_user_id:
            await message.reply_text(
                "ℹ️ Вы не ведёте диалог. Используйте /tickets"
            )
            return

        ticket = db.get_user_ticket(target_user_id)
        if not (ticket and ticket.status == "in_progress"):
            await message.reply_text(
                "ℹ️ Нет активного диалога. Используйте /tickets чтобы взять тикет."
            )
            return

        ticket.messages_count += 1
        db.save()

        try:
            await _forward_to_user(context, message, target_user_id, get_username(update))
            await message.reply_text("✉️ Доставлено")
        except Exception as exc:
            await message.reply_text(f"❌ Ошибка доставки: {exc}")
        return

    # ── Пользователь описывает проблему ───────────────────────────────────────
    if state == State.WAITING_PROBLEM:
        problem_text = message.text
        if not problem_text:
            await message.reply_text("✏️ Пожалуйста, опишите проблему текстом.")
            return
        if len(problem_text) < 10:
            await message.reply_text(
                "✏️ Слишком коротко! Опишите подробнее (минимум 10 символов)."
            )
            return

        username = get_username(update)
        ticket   = db.create_ticket(user.id, username, problem_text)

        await message.reply_text(
            f"✅ <b>Обращение #{ticket.ticket_id} создано!</b>\n\n"
            "⏳ Ожидайте подключения оператора.\n"
            "Среднее время ответа: ~5 минут\n\n"
            "💡 Можете дополнить описание — сообщения сохранятся.",
            parse_mode="HTML",
        )
        context.user_data["state"] = State.CHATTING

        keyboard = [[InlineKeyboardButton(
            f"📥 Принять тикет #{ticket.ticket_id}",
            callback_data=f"take_{ticket.ticket_id}",
        )]]
        await notify_operators(
            context,
            f"🆕 <b>Новое обращение #{ticket.ticket_id}</b>\n\n"
            f"👤 Пользователь: {username} (ID: <code>{user.id}</code>)\n"
            f"📝 Проблема:\n<i>{problem_text}</i>\n\n"
            f"🕐 {ticket.created_at}",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )
        return

    # ── Пользователь в чате с оператором ─────────────────────────────────────
    ticket = db.get_user_ticket(user.id)
    if ticket and ticket.status in ("open", "in_progress"):
        ticket.messages_count += 1
        db.save()

        if ticket.status == "open":
            await message.reply_text(
                "⏳ Оператор ещё не подключился. Ваше сообщение сохранено."
            )
            await notify_operators(
                context,
                f"💬 Новое сообщение в тикете #{ticket.ticket_id} "
                f"от {get_username(update)}:\n{message.text or '[медиа]'}",
            )
            return

        if ticket.operator_id:
            try:
                await _forward_to_operator(
                    context, message,
                    ticket.operator_id,
                    get_username(update),
                    ticket.ticket_id,
                )
            except Exception as exc:
                logger.error("Ошибка пересылки оператору: %s", exc)
        return

    await message.reply_text(
        "👋 Нажмите /start чтобы открыть меню и создать обращение."
    )


# ══════════════════════════════════════════════════════════════════════════════
# КОМАНДЫ ОПЕРАТОРА
# ══════════════════════════════════════════════════════════════════════════════


async def cmd_close(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not is_operator(user_id):
        await update.message.reply_text("⛔ Команда только для операторов.")
        return

    target_user_id = db.operator_sessions.get(user_id)
    if not target_user_id:
        await update.message.reply_text("ℹ️ У вас нет активного диалога.")
        return

    ticket = db.get_user_ticket(target_user_id)
    if not ticket:
        db.operator_sessions.pop(user_id, None)
        await update.message.reply_text("ℹ️ Тикет не найден. Сессия очищена.")
        return

    db.close_ticket(ticket.ticket_id)

    await update.message.reply_text(
        f"✅ Тикет <b>#{ticket.ticket_id}</b> закрыт.\n"
        f"Сообщений в диалоге: {ticket.messages_count}",
        parse_mode="HTML",
    )

    rating_keyboard = [[
        InlineKeyboardButton(f"{i}⭐", callback_data=f"rate_{ticket.ticket_id}_{i}")
        for i in range(1, 6)
    ]]
    try:
        await context.bot.send_message(
            chat_id=target_user_id,
            text="🎉 <b>Диалог завершён!</b>\n\n"
                 "Спасибо за обращение! Надеемся, что помогли 🙏\n\n"
                 "Пожалуйста, оцените работу оператора:",
            reply_markup=InlineKeyboardMarkup(rating_keyboard),
            parse_mode="HTML",
        )
    except Exception as exc:
        logger.error("Не удалось отправить прощание: %s", exc)

    context.user_data.pop("state", None)


async def cmd_tickets(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_operator(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для операторов.")
        return

    open_tickets = [
        t for t in db.tickets.values()
        if t.status in ("open", "in_progress")
    ]

    if not open_tickets:
        await update.message.reply_text("🎉 Нет открытых тикетов! Можно отдыхать ☕")
        return

    for t in sorted(open_tickets, key=lambda x: x.ticket_id):
        status = (
            "🟡 Ожидает"
            if t.status == "open"
            else f"🟢 В работе (оператор {t.operator_id})"
        )
        keyboard: list[list[InlineKeyboardButton]] = []
        if t.status == "open":
            keyboard = [[InlineKeyboardButton(
                f"📥 Принять #{t.ticket_id}",
                callback_data=f"take_{t.ticket_id}",
            )]]

        await update.message.reply_text(
            f"🎫 <b>Тикет #{t.ticket_id}</b>\n"
            f"👤 {t.username} (ID: <code>{t.user_id}</code>)\n"
            f"📋 {t.problem[:200]}\n"
            f"📊 {status}\n"
            f"🕐 {t.created_at}\n"
            f"💬 Сообщений: {t.messages_count}",
            reply_markup=InlineKeyboardMarkup(keyboard) if keyboard else None,
            parse_mode="HTML",
        )


async def cmd_ban(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_operator(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("Использование: /ban <user_id>")
        return
    try:
        target = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Неверный ID.")
        return
    if target == ADMIN_ID:
        await update.message.reply_text("⛔ Нельзя заблокировать главного администратора.")
        return
    db.banned_users.add(target)
    db.save()
    await update.message.reply_text(f"🚫 Пользователь {target} заблокирован.")


async def cmd_unban(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_operator(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("Использование: /unban <user_id>")
        return
    try:
        target = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Неверный ID.")
        return
    db.banned_users.discard(target)
    db.save()
    await update.message.reply_text(f"✅ Пользователь {target} разблокирован.")


async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_operator(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("Использование: /broadcast <текст>")
        return

    text         = " ".join(context.args)
    unique_users = set(t.user_id for t in db.tickets.values())
    sent, failed = 0, 0

    for uid in unique_users:
        try:
            await context.bot.send_message(
                chat_id=uid,
                text=f"📢 <b>Объявление от поддержки</b>\n\n{text}",
                parse_mode="HTML",
            )
            sent += 1
        except Exception:
            failed += 1

    await update.message.reply_text(
        f"📢 Рассылка завершена!\n✅ Доставлено: {sent}\n❌ Ошибок: {failed}"
    )


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Статистика по тикетам — только для операторов."""
    if not is_operator(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для операторов.")
        return

    all_t  = list(db.tickets.values())
    opened = sum(1 for t in all_t if t.status == "open")
    in_prg = sum(1 for t in all_t if t.status == "in_progress")
    closed = sum(1 for t in all_t if t.status == "closed")
    rated  = [t.rating for t in all_t if t.rating is not None]
    avg    = round(sum(rated) / len(rated), 2) if rated else "—"

    await update.message.reply_text(
        "📈 <b>Статистика тикетов</b>\n\n"
        f"Всего:        {len(all_t)}\n"
        f"🟡 Ожидают:  {opened}\n"
        f"🟢 В работе: {in_prg}\n"
        f"⚪ Закрытых: {closed}\n"
        f"⭐ Ср. оценка: {avg}",
        parse_mode="HTML",
    )


# ══════════════════════════════════════════════════════════════════════════════
# КОМАНДЫ АДМИНИСТРАТОРА
# ══════════════════════════════════════════════════════════════════════════════


async def cmd_addop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Добавить оператора — только для главного администратора."""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для администратора.")
        return
    if not context.args:
        await update.message.reply_text("Использование: /addop <user_id>")
        return
    try:
        new_op = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Неверный ID.")
        return
    if new_op in OPERATOR_IDS:
        await update.message.reply_text(f"ℹ️ Пользователь {new_op} уже является оператором.")
        return
    OPERATOR_IDS.append(new_op)
    await update.message.reply_text(f"✅ Пользователь {new_op} добавлен как оператор.")
    try:
        await context.bot.send_message(
            chat_id=new_op,
            text="🎉 Вы назначены оператором техподдержки!\n\n"
                 "Используйте /tickets чтобы видеть обращения.",
        )
    except Exception:
        pass


async def cmd_removeop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Удалить оператора — только для главного администратора."""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для администратора.")
        return
    if not context.args:
        await update.message.reply_text("Использование: /removeop <user_id>")
        return
    try:
        target = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Неверный ID.")
        return
    if target == ADMIN_ID:
        await update.message.reply_text("⛔ Нельзя удалить главного администратора.")
        return
    if target not in OPERATOR_IDS:
        await update.message.reply_text(f"ℹ️ Пользователь {target} не является оператором.")
        return
    OPERATOR_IDS.remove(target)
    await update.message.reply_text(f"✅ Пользователь {target} удалён из операторов.")
    try:
        await context.bot.send_message(
            chat_id=target,
            text="ℹ️ Ваши права оператора были отозваны администратором.",
        )
    except Exception:
        pass


async def cmd_operators(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Список операторов — только для главного администратора."""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для администратора.")
        return
    lines = ["👑 Операторы техподдержки:\n"]
    for i, op_id in enumerate(OPERATOR_IDS, 1):
        crown = " 👑 (Администратор)" if op_id == ADMIN_ID else ""
        lines.append(f"{i}. <code>{op_id}</code>{crown}")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


# ══════════════════════════════════════════════════════════════════════════════
# ЗАПУСК
# ══════════════════════════════════════════════════════════════════════════════


def main() -> None:
    print("🚀 Запуск бота техподдержки...")
    print(f"   Администратор: {ADMIN_ID}")
    print(f"   Операторы:     {OPERATOR_IDS}")
    print(f"   Данные:        {DATA_FILE}")

    app = Application.builder().token(BOT_TOKEN).build()

    # Пользовательские и общие команды
    app.add_handler(CommandHandler("start",     cmd_start))
    app.add_handler(CommandHandler("help",      cmd_help))

    # Команды оператора
    app.add_handler(CommandHandler("close",     cmd_close))
    app.add_handler(CommandHandler("tickets",   cmd_tickets))
    app.add_handler(CommandHandler("ban",       cmd_ban))
    app.add_handler(CommandHandler("unban",     cmd_unban))
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    app.add_handler(CommandHandler("stats",     cmd_stats))

    # Команды администратора
    app.add_handler(CommandHandler("addop",     cmd_addop))
    app.add_handler(CommandHandler("removeop",  cmd_removeop))
    app.add_handler(CommandHandler("operators", cmd_operators))

    # Inline-кнопки
    app.add_handler(CallbackQueryHandler(callback_handler))

    # Все сообщения (текст, фото, документы, стикеры, голосовые, кружочки)
    app.add_handler(MessageHandler(
        filters.TEXT
        | filters.PHOTO
        | filters.Document.ALL
        | filters.Sticker.ALL
        | filters.VOICE
        | filters.VIDEO_NOTE,
        handle_user_message,
    ))

    print("✅ Бот запущен! Ctrl+C для остановки.\n")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()