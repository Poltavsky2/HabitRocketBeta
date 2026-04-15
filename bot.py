import asyncio
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder


DB_PATH = "habit_tracker.db"
UTC = timezone.utc


LEVELS = [
    (1, 0, "🌱 Новичок"),
    (2, 5, "🔹 Начинающий"),
    (3, 20, "📘 Ученик"),
    (4, 100, "💪 Практик"),
    (5, 250, "🔥 Стабильный"),
    (6, 600, "⚡ Продвинутый"),
    (7, 1500, "🧠 Мастер"),
    (8, 4000, "🏆 Эксперт"),
    (9, 13000, "👑 Легенда"),
    (10, 40000, "🚀 Архитектор"),
]

RESET_REASONS = {
    "failed": "😞 Провалился",
    "aware": "🧠 Осознанно сбросил",
    "motivation": "📉 Потерял мотивацию",
}


def now_utc() -> datetime:
    return datetime.now(tz=UTC)


def dt_to_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def iso_to_dt(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def load_env_from_file(path: str = ".env") -> None:
    if not os.path.exists(path):
        return
    try:
        # Support common Windows encodings for .env files.
        raw_bytes = b""
        with open(path, "rb") as f:
            raw_bytes = f.read()
        content = None
        for enc in ("utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "cp1251"):
            try:
                content = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if content is None:
            return

        for raw in content.splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip().lstrip("\ufeff")
            value = value.strip().strip('"').strip("'")
            # Override missing or empty env values from .env
            if key and (key not in os.environ or not (os.environ.get(key) or "").strip()):
                os.environ[key] = value
    except (OSError, UnicodeDecodeError):
        return


def duration_text(created_at: datetime) -> str:
    delta = now_utc() - created_at
    return duration_seconds_text(int(delta.total_seconds()))


def duration_seconds_text(total_seconds: int) -> str:
    total_hours = int(total_seconds // 3600)
    if total_hours < 24:
        return f"{total_hours} часов"
    days = total_hours // 24
    hours = total_hours % 24
    if hours == 0:
        return f"{days} дней"
    return f"{days} дней {hours} часов"


def compute_habit_xp(created_at: datetime) -> int:
    delta = now_utc() - created_at
    days = int(delta.total_seconds() // 86400)
    if days < 4:
        return 0

    xp = 5
    if days < 30:
        return xp

    xp += 20
    extra_months = days // 30 - 1
    monthly_bonus = 20
    for _ in range(extra_months):
        monthly_bonus = round(monthly_bonus * 1.1)
        xp += monthly_bonus
    return xp


def level_from_xp(total_xp: int) -> tuple[int, str, int]:
    current_level = LEVELS[0]
    for level in LEVELS:
        if total_xp >= level[1]:
            current_level = level
    idx = current_level[0] - 1
    if idx + 1 < len(LEVELS):
        next_threshold = LEVELS[idx + 1][1]
        to_next = max(0, next_threshold - total_xp)
    else:
        to_next = 0
    return current_level[0], current_level[2], to_next


@dataclass
class PendingReason:
    user_id: int
    habit_id: int
    action_type: str
    category_key: str
    created_at: datetime
    reminded: int


class DB:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self._init()

    def _init(self) -> None:
        c = self.conn.cursor()
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                total_xp INTEGER NOT NULL DEFAULT 0,
                level INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS habits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                best_seconds INTEGER NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS reset_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                habit_id INTEGER NOT NULL,
                reason_category TEXT NOT NULL,
                reason_text TEXT NOT NULL,
                happened_at TEXT NOT NULL
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS pending_reason (
                user_id INTEGER PRIMARY KEY,
                habit_id INTEGER NOT NULL,
                action_type TEXT NOT NULL,
                category_key TEXT NOT NULL,
                created_at TEXT NOT NULL,
                reminded INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        self.conn.commit()

    def ensure_user(self, user_id: int) -> None:
        c = self.conn.cursor()
        c.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,))
        row = c.fetchone()
        if row:
            return
        c.execute(
            "INSERT INTO users(user_id, total_xp, level, created_at) VALUES(?, 0, 1, ?)",
            (user_id, dt_to_iso(now_utc())),
        )
        self.conn.commit()

    def habits_of_user(self, user_id: int):
        c = self.conn.cursor()
        c.execute("SELECT * FROM habits WHERE user_id = ? ORDER BY id DESC", (user_id,))
        return c.fetchall()

    def habit_by_id(self, user_id: int, habit_id: int):
        c = self.conn.cursor()
        c.execute("SELECT * FROM habits WHERE id = ? AND user_id = ?", (habit_id, user_id))
        return c.fetchone()

    def add_habit(self, user_id: int, name: str) -> None:
        c = self.conn.cursor()
        c.execute(
            "INSERT INTO habits(user_id, name, created_at, best_seconds, attempts) VALUES(?, ?, ?, 0, 1)",
            (user_id, name, dt_to_iso(now_utc())),
        )
        self.conn.commit()

    def user_row(self, user_id: int):
        c = self.conn.cursor()
        c.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        return c.fetchone()

    def set_user_stats(self, user_id: int, total_xp: int, level: int):
        c = self.conn.cursor()
        c.execute(
            "UPDATE users SET total_xp = ?, level = ? WHERE user_id = ?",
            (total_xp, level, user_id),
        )
        self.conn.commit()

    def set_pending_reason(
        self, user_id: int, habit_id: int, action_type: str, category_key: str
    ) -> None:
        c = self.conn.cursor()
        c.execute(
            """
            INSERT INTO pending_reason(user_id, habit_id, action_type, category_key, created_at, reminded)
            VALUES(?, ?, ?, ?, ?, 0)
            ON CONFLICT(user_id) DO UPDATE SET
              habit_id = excluded.habit_id,
              action_type = excluded.action_type,
              category_key = excluded.category_key,
              created_at = excluded.created_at,
              reminded = 0
            """,
            (user_id, habit_id, action_type, category_key, dt_to_iso(now_utc())),
        )
        self.conn.commit()

    def get_pending_reason(self, user_id: int) -> Optional[PendingReason]:
        c = self.conn.cursor()
        c.execute("SELECT * FROM pending_reason WHERE user_id = ?", (user_id,))
        row = c.fetchone()
        if not row:
            return None
        return PendingReason(
            user_id=row["user_id"],
            habit_id=row["habit_id"],
            action_type=row["action_type"],
            category_key=row["category_key"],
            created_at=iso_to_dt(row["created_at"]),
            reminded=row["reminded"],
        )

    def mark_pending_reminded(self, user_id: int) -> None:
        c = self.conn.cursor()
        c.execute("UPDATE pending_reason SET reminded = 1 WHERE user_id = ?", (user_id,))
        self.conn.commit()

    def clear_pending_reason(self, user_id: int) -> None:
        c = self.conn.cursor()
        c.execute("DELETE FROM pending_reason WHERE user_id = ?", (user_id,))
        self.conn.commit()

    def reset_habit(self, user_id: int, habit_id: int, reason_category: str, reason_text: str) -> None:
        c = self.conn.cursor()
        c.execute("SELECT * FROM habits WHERE id = ? AND user_id = ?", (habit_id, user_id))
        habit = c.fetchone()
        if not habit:
            return
        created_at = iso_to_dt(habit["created_at"])
        streak_seconds = int((now_utc() - created_at).total_seconds())
        best_seconds = max(habit["best_seconds"], streak_seconds)
        c.execute(
            """
            UPDATE habits
            SET created_at = ?, best_seconds = ?, attempts = attempts + 1
            WHERE id = ? AND user_id = ?
            """,
            (dt_to_iso(now_utc()), best_seconds, habit_id, user_id),
        )
        c.execute(
            """
            INSERT INTO reset_history(user_id, habit_id, reason_category, reason_text, happened_at)
            VALUES(?, ?, ?, ?, ?)
            """,
            (user_id, habit_id, reason_category, reason_text, dt_to_iso(now_utc())),
        )
        self.conn.commit()

    def delete_habit(self, user_id: int, habit_id: int, reason_text: str) -> None:
        c = self.conn.cursor()
        c.execute(
            """
            INSERT INTO reset_history(user_id, habit_id, reason_category, reason_text, happened_at)
            VALUES(?, ?, ?, ?, ?)
            """,
            (user_id, habit_id, "deleted", reason_text, dt_to_iso(now_utc())),
        )
        c.execute("DELETE FROM reset_history WHERE user_id = ? AND habit_id = ?", (user_id, habit_id))
        c.execute("DELETE FROM habits WHERE id = ? AND user_id = ?", (habit_id, user_id))
        self.conn.commit()

    def get_active_habit_stats(self, user_id: int):
        habits = self.habits_of_user(user_id)
        total = 0
        details = []
        for h in habits:
            created_at = iso_to_dt(h["created_at"])
            xp = compute_habit_xp(created_at)
            total += xp
            details.append((h, xp))
        return total, details


db = DB(DB_PATH)
dp = Dispatcher()
waiting_add_habit: set[int] = set()
reminder_tasks: dict[int, asyncio.Task] = {}


def main_menu_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="👤 Профиль", callback_data="menu:profile")
    b.button(text="📊 Статистика", callback_data="menu:stats")
    b.button(text="🏆 Награды", callback_data="menu:awards")
    b.button(text="📖 Инструкция", callback_data="menu:help")
    b.adjust(1)
    return b.as_markup()


def back_main_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🏠 Главное меню", callback_data="menu:home")
    return b.as_markup()


def profile_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="➕ Добавить привычку", callback_data="profile:add")
    b.button(text="⚙️ Управление привычкой", callback_data="profile:manage")
    b.button(text="🔙 Назад", callback_data="menu:home")
    b.adjust(1)
    return b.as_markup()


def stats_period_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="📅 Сегодня", callback_data="stats:today")
    b.button(text="📅 Неделя", callback_data="stats:week")
    b.button(text="📅 Месяц", callback_data="stats:month")
    b.button(text="📅 Всё время", callback_data="stats:all")
    b.button(text="🔙 Назад", callback_data="menu:home")
    b.adjust(1)
    return b.as_markup()


def back_to_stats_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🔙 Назад", callback_data="menu:stats")
    return b.as_markup()


def back_to_home_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🔙 Назад", callback_data="menu:home")
    return b.as_markup()


def after_add_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="👤 Перейти в профиль", callback_data="menu:profile")
    b.button(text="➕ Добавить ещё", callback_data="profile:add")
    b.button(text="🔙 Назад", callback_data="menu:profile")
    b.adjust(1)
    return b.as_markup()


def habits_manage_kb(habits) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for h in habits:
        b.button(text=h["name"], callback_data=f"habit:view:{h['id']}")
    b.button(text="🔙 Назад", callback_data="menu:profile")
    b.adjust(1)
    return b.as_markup()


def habit_actions_kb(habit_id: int) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🔄 Сбросить", callback_data=f"habit:reset:{habit_id}")
    b.button(text="❌ Удалить", callback_data=f"habit:delete:{habit_id}")
    b.button(text="🔙 Назад", callback_data="profile:manage")
    b.adjust(1)
    return b.as_markup()


def reset_reason_kb(habit_id: int) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="😞 Провалился", callback_data=f"habit:reset_reason:{habit_id}:failed")
    b.button(text="🧠 Осознанно сбросил", callback_data=f"habit:reset_reason:{habit_id}:aware")
    b.button(text="📉 Потерял мотивацию", callback_data=f"habit:reset_reason:{habit_id}:motivation")
    b.button(text="🔙 Назад", callback_data=f"habit:view:{habit_id}")
    b.adjust(1)
    return b.as_markup()


def delete_confirm_kb(habit_id: int) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="✅ Да, удалить", callback_data=f"habit:delete_confirm:{habit_id}:yes")
    b.button(text="❌ Нет", callback_data=f"habit:delete_confirm:{habit_id}:no")
    b.button(text="🔙 Назад", callback_data=f"habit:view:{habit_id}")
    b.adjust(1)
    return b.as_markup()


def format_profile(user_id: int) -> str:
    total_xp, details = db.get_active_habit_stats(user_id)
    _, level_name, to_next = level_from_xp(total_xp)
    habits_lines = []
    for h, _ in details:
        habits_lines.append(f"{h['name']} — {duration_text(iso_to_dt(h['created_at']))}")
    habits_text = "\n".join(habits_lines) if habits_lines else "Нет активных привычек"
    return (
        "👤 Ваш профиль\n\n"
        f"Уровень: {level_name}\n"
        f"Опыт: {total_xp} XP\n"
        f"До следующего уровня: {to_next} XP\n\n"
        "📌 Активные привычки\n\n"
        f"{habits_text}"
    )


async def sync_user_xp_and_level(bot: Bot, user_id: int) -> None:
    db.ensure_user(user_id)
    row = db.user_row(user_id)
    old_level = row["level"]
    total_xp, _ = db.get_active_habit_stats(user_id)
    new_level, level_name, _ = level_from_xp(total_xp)
    db.set_user_stats(user_id, total_xp, new_level)
    if new_level > old_level:
        await bot.send_message(
            user_id,
            (
                "🎉 Поздравляем!\n\n"
                "Вы достигли нового уровня\n\n"
                f"{level_name} ({new_level} уровень)\n\n"
                "Продолжайте в том же духе!"
            ),
        )


async def schedule_reason_reminder(bot: Bot, user_id: int) -> None:
    existing = reminder_tasks.get(user_id)
    if existing and not existing.done():
        existing.cancel()

    async def _job():
        await asyncio.sleep(600)
        pending = db.get_pending_reason(user_id)
        if not pending:
            return
        if pending.reminded:
            return
        db.mark_pending_reminded(user_id)
        if pending.action_type == "reset":
            text = "Вы не указали причину сброса привычки.\nПожалуйста, напишите краткую причину."
        else:
            text = "Вы не указали причину удаления привычки.\nПожалуйста, напишите краткую причину."
        await bot.send_message(user_id, text)

    reminder_tasks[user_id] = asyncio.create_task(_job())


@dp.message(CommandStart())
async def on_start(message: Message):
    db.ensure_user(message.from_user.id)
    await sync_user_xp_and_level(message.bot, message.from_user.id)
    text = (
        "👋 Добро пожаловать в Habit Tracker\n\n"
        "Я помогу тебе:\n\n"
        "• Отслеживать привычки\n"
        "• Смотреть статистику\n"
        "• Получать награды за привычки\n\n"
        "Выбери действие:"
    )
    await message.answer(text, reply_markup=main_menu_kb())


@dp.callback_query(F.data == "menu:home")
async def cb_menu_home(call: CallbackQuery):
    await call.message.edit_text(
        "👋 Добро пожаловать в Habit Tracker\n\nВыбери действие:",
        reply_markup=main_menu_kb(),
    )
    await call.answer()


@dp.callback_query(F.data == "menu:profile")
async def cb_profile(call: CallbackQuery):
    user_id = call.from_user.id
    db.ensure_user(user_id)
    await sync_user_xp_and_level(call.bot, user_id)
    await call.message.edit_text(format_profile(user_id), reply_markup=profile_kb())
    await call.answer()


@dp.callback_query(F.data == "profile:add")
async def cb_add_habit(call: CallbackQuery):
    waiting_add_habit.add(call.from_user.id)
    await call.message.edit_text("Введите название привычки:", reply_markup=back_main_kb())
    await call.answer()


@dp.message(F.from_user != None)
async def on_text_flow(message: Message):
    user_id = message.from_user.id
    pending = db.get_pending_reason(user_id)

    if pending is not None:
        if message.content_type != "text":
            if pending.action_type == "reset":
                await message.answer("Пожалуйста, отправьте текстовое сообщение с причиной сброса.")
            else:
                await message.answer("Пожалуйста, отправьте текстовую причину удаления привычки.")
            return

        reason = (message.text or "").strip()
        if len(reason) > 300:
            await message.answer("Максимум 300 символов")
            return
        if not reason:
            await message.answer("Причина не должна быть пустой. Напишите короткий текст.")
            return

        habit = db.habit_by_id(user_id, pending.habit_id)
        if not habit:
            db.clear_pending_reason(user_id)
            await message.answer("Привычка не найдена.", reply_markup=back_main_kb())
            return

        if pending.action_type == "reset":
            db.reset_habit(user_id, pending.habit_id, pending.category_key, reason)
            db.clear_pending_reason(user_id)
            await sync_user_xp_and_level(message.bot, user_id)
            await message.answer(
                "⚠️ Привычка сброшена\n\nНакопленный опыт сброшен\nНачинаем заново 💪",
                reply_markup=back_main_kb(),
            )
        else:
            db.delete_habit(user_id, pending.habit_id, reason)
            db.clear_pending_reason(user_id)
            await sync_user_xp_and_level(message.bot, user_id)
            await message.answer(
                "❌ Привычка удалена\n\nВесь накопленный прогресс удален",
                reply_markup=back_main_kb(),
            )
        return

    if user_id in waiting_add_habit:
        if message.content_type != "text":
            await message.answer("Пожалуйста, введите название привычки текстом.")
            return
        name = (message.text or "").strip()
        if not name:
            await message.answer("Название привычки не может быть пустым.")
            return
        if len(name) > 100:
            await message.answer("Название слишком длинное. Максимум 100 символов.")
            return
        db.add_habit(user_id, name)
        waiting_add_habit.discard(user_id)
        await sync_user_xp_and_level(message.bot, user_id)
        await message.answer("✅ Привычка добавлена", reply_markup=after_add_kb())
        return


@dp.callback_query(F.data == "profile:manage")
async def cb_manage(call: CallbackQuery):
    habits = db.habits_of_user(call.from_user.id)
    if not habits:
        await call.message.edit_text("Активных привычек пока нет.", reply_markup=profile_kb())
        await call.answer()
        return
    await call.message.edit_text("Выберите привычку:", reply_markup=habits_manage_kb(habits))
    await call.answer()


@dp.callback_query(F.data.startswith("habit:view:"))
async def cb_habit_view(call: CallbackQuery):
    habit_id = int(call.data.split(":")[2])
    habit = db.habit_by_id(call.from_user.id, habit_id)
    if not habit:
        await call.answer("Привычка не найдена", show_alert=True)
        return
    created = iso_to_dt(habit["created_at"])
    streak_seconds = int((now_utc() - created).total_seconds())
    best_seconds = max(habit["best_seconds"], streak_seconds)
    best_text = duration_seconds_text(best_seconds)
    text = (
        f"{habit['name']}\n\n"
        f"⏱ Держится:\n{duration_text(created)}\n\n"
        "📊 Статистика:\n"
        f"Лучший результат: {best_text}\n"
        f"Всего попыток: {habit['attempts']}"
    )
    await call.message.edit_text(text, reply_markup=habit_actions_kb(habit_id))
    await call.answer()


@dp.callback_query(F.data.startswith("habit:reset:"))
async def cb_reset_prompt(call: CallbackQuery):
    habit_id = int(call.data.split(":")[2])
    habit = db.habit_by_id(call.from_user.id, habit_id)
    if not habit:
        await call.answer("Привычка не найдена", show_alert=True)
        return
    await call.message.edit_text(
        "⚠️ Привычка будет сброшена!\nУкажите причину сброса, это необходимо для Вашей статистики!",
        reply_markup=reset_reason_kb(habit_id),
    )
    await call.answer()


@dp.callback_query(F.data.startswith("habit:reset_reason:"))
async def cb_reset_reason_selected(call: CallbackQuery):
    _, _, habit_id_s, reason_key = call.data.split(":")
    habit_id = int(habit_id_s)
    if reason_key not in RESET_REASONS:
        await call.answer("Неизвестная причина", show_alert=True)
        return
    db.set_pending_reason(call.from_user.id, habit_id, "reset", reason_key)
    await schedule_reason_reminder(call.bot, call.from_user.id)
    await call.message.edit_text(
        f"{RESET_REASONS[reason_key]} Вы выбрали: {RESET_REASONS[reason_key].split(' ', 1)[1]}\n\n"
        "Пожалуйста, кратко опишите причину сброса:"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("habit:delete:"))
async def cb_delete_prompt(call: CallbackQuery):
    habit_id = int(call.data.split(":")[2])
    habit = db.habit_by_id(call.from_user.id, habit_id)
    if not habit:
        await call.answer("Привычка не найдена", show_alert=True)
        return
    await call.message.edit_text(
        "⚠️ Вы уверены, что хотите удалить привычку?\n\n"
        "Удаление привычки приведет к:\n\n"
        "• Удалению всей статистики\n"
        "• Удалению накопленного опыта\n"
        "• Удалению истории сбросов\n"
        "• Удалению прогресса",
        reply_markup=delete_confirm_kb(habit_id),
    )
    await call.answer()


@dp.callback_query(F.data.startswith("habit:delete_confirm:"))
async def cb_delete_confirm(call: CallbackQuery):
    _, _, habit_id_s, decision = call.data.split(":")
    habit_id = int(habit_id_s)
    if decision == "no":
        await cb_habit_view(call)
        return
    db.set_pending_reason(call.from_user.id, habit_id, "delete", "delete")
    await schedule_reason_reminder(call.bot, call.from_user.id)
    await call.message.edit_text(
        "⚠️ Вы удаляете привычку\n\nПожалуйста, укажите причину удаления:\n\n"
        "Пример:\n"
        "Привычка больше не актуальна\n"
        "Достиг цели\n"
        "Добавил по ошибке\n"
        "Хочу начать заново"
    )
    await call.answer()


@dp.callback_query(F.data == "menu:stats")
async def cb_stats(call: CallbackQuery):
    await call.message.edit_text("Выберите период:", reply_markup=stats_period_kb())
    await call.answer()


def stats_for_period(user_id: int, days_limit: Optional[int]) -> str:
    habits = db.habits_of_user(user_id)
    if not habits:
        return "Нет данных по привычкам."
    lines = []
    for h in habits:
        created = iso_to_dt(h["created_at"])
        delta_days = int((now_utc() - created).total_seconds() // 86400)
        value = delta_days
        if days_limit is not None:
            value = min(value, days_limit)
        lines.append(f"{h['name']} — {value} дней")
    return "\n".join(lines)


@dp.callback_query(F.data.startswith("stats:"))
async def cb_stats_period(call: CallbackQuery):
    period = call.data.split(":")[1]
    title = {
        "today": "📊 Статистика за сегодня",
        "week": "📊 Статистика за неделю",
        "month": "📊 Статистика за месяц",
        "all": "📊 Статистика за всё время",
    }.get(period, "📊 Статистика")
    limit = {"today": 1, "week": 7, "month": 30, "all": None}.get(period)
    await call.message.edit_text(
        f"{title}\n\n{stats_for_period(call.from_user.id, limit)}",
        reply_markup=back_to_stats_kb(),
    )
    await call.answer()


@dp.callback_query(F.data == "menu:awards")
async def cb_awards(call: CallbackQuery):
    habits = db.habits_of_user(call.from_user.id)
    days_max = 0
    if habits:
        days_max = max(int((now_utc() - iso_to_dt(h["created_at"])).total_seconds() // 86400) for h in habits)
    first_habit = "🔓" if len(habits) >= 1 else "🔒"
    day3 = "🔓" if days_max >= 3 else "🔒"
    day7 = "🔓" if days_max >= 7 else "🔒"
    day30 = "🔓" if days_max >= 30 else "🔒"
    text = (
        "🏆 Ваши награды\n\n"
        f"{first_habit} Первая привычка\n"
        f"{day3} 3 дня подряд\n\n"
        f"{day7} 7 дней подряд\n"
        f"{day30} 30 дней подряд"
    )
    await call.message.edit_text(
        text,
        reply_markup=back_to_home_kb(),
    )
    await call.answer()


@dp.callback_query(F.data == "menu:help")
async def cb_help(call: CallbackQuery):
    text = (
        "📖 Инструкция\n\n"
        "Этот бот помогает:\n\n"
        "• Отслеживать привычки\n"
        "• Получать опыт\n"
        "• Повышать уровень\n"
        "• Получать награды"
    )
    await call.message.edit_text(
        text,
        reply_markup=back_to_home_kb(),
    )
    await call.answer()


async def startup_sync(bot: Bot):
    c = db.conn.cursor()
    c.execute("SELECT user_id FROM users")
    rows = c.fetchall()
    for row in rows:
        await sync_user_xp_and_level(bot, row["user_id"])


async def main():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    # Load both local and cwd .env to avoid path mismatch on Windows terminals
    load_env_from_file(os.path.join(script_dir, ".env"))
    load_env_from_file(os.path.join(os.getcwd(), ".env"))
    token = (
        os.environ.get("TELEGRAM_BOT_TOKEN")
        or os.environ.get("BOT_TOKEN")
        or os.environ.get("TOKEN")
    )
    if not token:
        raise RuntimeError(
            "Bot token not found. Set TELEGRAM_BOT_TOKEN (or BOT_TOKEN), "
            "or create .env with TELEGRAM_BOT_TOKEN=your_token"
        )
    bot = Bot(token=token)
    await startup_sync(bot)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
