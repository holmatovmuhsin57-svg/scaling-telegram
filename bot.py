"""Telegram-бот с расписанием пар."""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, time, timedelta
from pathlib import Path

from telegram import KeyboardButton, ReplyKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from timetable import DAY_NAMES_RU, Timetable

BASE_DIR = Path(__file__).parent
SCHEDULE_FILE = Path(os.getenv("SCHEDULE_FILE", BASE_DIR / "schedule.json"))
SUBSCRIBERS_FILE = Path(os.getenv("SUBSCRIBERS_FILE", BASE_DIR / "subscribers.json"))

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("schedule-bot")

tt = Timetable.load(SCHEDULE_FILE)

BTN_TODAY = "📅 Сегодня"
BTN_TOMORROW = "➡️ Завтра"
BTN_WEEK = "🗓 Неделя"
BTN_NEXT = "⏭ Следующая пара"

KEYBOARD = ReplyKeyboardMarkup(
    [[KeyboardButton(BTN_TODAY), KeyboardButton(BTN_TOMORROW)],
     [KeyboardButton(BTN_NEXT), KeyboardButton(BTN_WEEK)]],
    resize_keyboard=True,
)


# ---------- команды ----------

async def reply(update: Update, text: str) -> None:
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=KEYBOARD)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply(
        update,
        "Привет! Я бот с расписанием пар 📚\n\n"
        "/today — пары на сегодня\n"
        "/tomorrow — пары на завтра\n"
        "/week — расписание на неделю\n"
        "/nextweek — на следующую неделю\n"
        "/next — следующая пара\n"
        "/remind_on — присылать напоминание перед парой\n"
        "/remind_off — выключить напоминания\n"
        "/daily_on — присылать расписание каждый вечер на завтра\n"
        "/daily_off — выключить вечернюю рассылку",
    )


async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply(update, tt.format_day(tt.now().date()))


async def cmd_tomorrow(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply(update, tt.format_day(tt.now().date() + timedelta(days=1)))


async def cmd_week(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply(update, tt.format_week(tt.now().date()))


async def cmd_nextweek(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply(update, tt.format_week(tt.now().date() + timedelta(days=7)))


async def cmd_next(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    now = tt.now()
    parts = []
    current = tt.current_lesson(now)
    if current:
        left = datetime.combine(now.date(), current.end, tt.tz) - now
        parts.append(f"🟢 Сейчас идёт (осталось {int(left.total_seconds() // 60)} мин):\n{current.format()}")
    nxt = tt.next_lesson(now)
    if nxt:
        day, lesson = nxt
        if day == now.date():
            when = "сегодня"
        elif day == now.date() + timedelta(days=1):
            when = "завтра"
        else:
            when = f"{DAY_NAMES_RU[day.weekday()].lower()}, {day:%d.%m}"
        parts.append(f"⏭ Следующая пара — {when}:\n{nxt[1].format()}")
    else:
        parts.append("В ближайшие две недели пар нет 🎉")
    await reply(update, "\n\n".join(parts))


async def cmd_remind_on(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    subs = context.bot_data["remind"]
    subs.add(update.effective_chat.id)
    save_all(context)
    await reply(update, f"🔔 Напоминания включены: напишу за {tt.remind_before} мин до начала пары.")


async def cmd_remind_off(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.bot_data["remind"].discard(update.effective_chat.id)
    save_all(context)
    await reply(update, "🔕 Напоминания выключены.")


async def cmd_daily_on(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.bot_data["daily"].add(update.effective_chat.id)
    save_all(context)
    await reply(update, f"🌙 Каждый день в {DAILY_TIME:%H:%M} пришлю расписание на завтра.")


async def cmd_daily_off(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.bot_data["daily"].discard(update.effective_chat.id)
    save_all(context)
    await reply(update, "Вечерняя рассылка выключена.")


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    handlers = {BTN_TODAY: cmd_today, BTN_TOMORROW: cmd_tomorrow, BTN_WEEK: cmd_week, BTN_NEXT: cmd_next}
    handler = handlers.get(update.effective_message.text)
    if handler:
        await handler(update, context)
    else:
        await cmd_start(update, context)


# ---------- фоновые задачи ----------

DAILY_TIME = time.fromisoformat(os.getenv("DAILY_TIME", "20:00"))


def save_all(context: ContextTypes.DEFAULT_TYPE) -> None:
    data = {"remind": sorted(context.bot_data["remind"]), "daily": sorted(context.bot_data["daily"])}
    SUBSCRIBERS_FILE.write_text(json.dumps(data), encoding="utf-8")


def load_all() -> dict[str, set[int]]:
    try:
        data = json.loads(SUBSCRIBERS_FILE.read_text(encoding="utf-8"))
        return {"remind": set(data.get("remind", [])), "daily": set(data.get("daily", []))}
    except (FileNotFoundError, json.JSONDecodeError):
        return {"remind": set(), "daily": set()}


async def broadcast(context: ContextTypes.DEFAULT_TYPE, chat_ids: set[int], text: str) -> None:
    for chat_id in list(chat_ids):
        try:
            await context.bot.send_message(chat_id, text, parse_mode=ParseMode.HTML)
        except Exception as e:  # пользователь заблокировал бота и т.п.
            log.warning("Не удалось отправить в %s: %s", chat_id, e)


async def check_reminders(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Запускается раз в минуту: напоминает о парах, которые начнутся через N минут."""
    now = tt.now().replace(second=0, microsecond=0)
    target = now + timedelta(minutes=tt.remind_before)
    for lesson in tt.lessons_for(target.date()):
        if lesson.start.hour == target.hour and lesson.start.minute == target.minute:
            await broadcast(
                context,
                context.bot_data["remind"],
                f"⏰ Через {tt.remind_before} мин начинается пара:\n\n{lesson.format()}",
            )


async def send_daily(context: ContextTypes.DEFAULT_TYPE) -> None:
    tomorrow = tt.now().date() + timedelta(days=1)
    await broadcast(context, context.bot_data["daily"], "🌙 Расписание на завтра:\n\n" + tt.format_day(tomorrow))


async def post_init(app: Application) -> None:
    app.bot_data.update(load_all())
    await app.bot.set_my_commands([
        ("today", "Пары на сегодня"),
        ("tomorrow", "Пары на завтра"),
        ("week", "Расписание на неделю"),
        ("nextweek", "Расписание на следующую неделю"),
        ("next", "Следующая пара"),
        ("remind_on", "Включить напоминания перед парой"),
        ("remind_off", "Выключить напоминания"),
        ("daily_on", "Расписание на завтра каждый вечер"),
        ("daily_off", "Выключить вечернюю рассылку"),
    ])


def main() -> None:
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("Укажи токен бота в переменной окружения BOT_TOKEN (получить у @BotFather).")

    app = Application.builder().token(token).post_init(post_init).build()

    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(CommandHandler("today", cmd_today))
    app.add_handler(CommandHandler("tomorrow", cmd_tomorrow))
    app.add_handler(CommandHandler("week", cmd_week))
    app.add_handler(CommandHandler("nextweek", cmd_nextweek))
    app.add_handler(CommandHandler("next", cmd_next))
    app.add_handler(CommandHandler("remind_on", cmd_remind_on))
    app.add_handler(CommandHandler("remind_off", cmd_remind_off))
    app.add_handler(CommandHandler("daily_on", cmd_daily_on))
    app.add_handler(CommandHandler("daily_off", cmd_daily_off))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    # Проверка напоминаний — в начале каждой минуты.
    first = 60 - datetime.now().second
    app.job_queue.run_repeating(check_reminders, interval=60, first=first)
    app.job_queue.run_daily(send_daily, time=DAILY_TIME.replace(tzinfo=tt.tz))

    log.info("Бот запущен")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
