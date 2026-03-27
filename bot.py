import logging
import asyncio
from datetime import datetime

import pytz
from telegram import Update, Bot, ChatMember
from telegram.ext import (
    Application, CommandHandler, ContextTypes,
    MessageHandler, filters
)

from database import Database
from scheduler import TaskScheduler
from config import BOT_TOKEN, TIMEZONE, SUPERADMIN_IDS

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

db = Database()
TZ = pytz.timezone(TIMEZONE)


# ─── Проверка прав ────────────────────────────────────────────────────────────

def is_superadmin(user_id: int) -> bool:
    """Суперадмин — указан в config.py. Может управлять из любого чата."""
    return user_id in SUPERADMIN_IDS


async def is_group_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """
    Возвращает True если пользователь является администратором
    или создателем группы/супергруппы, а также если он суперадмин бота.
    """
    user_id = update.effective_user.id

    # Суперадмин всегда имеет права
    if is_superadmin(user_id):
        return True

    # В личном чате (не группа) — только суперадмин
    chat = update.effective_chat
    if chat.type == 'private':
        return False

    try:
        member = await context.bot.get_chat_member(chat.id, user_id)
        logger.info(f"Проверка прав: user_id={user_id}, chat_id={chat.id}, status={member.status}")
        return member.status in (ChatMember.ADMINISTRATOR, ChatMember.OWNER)
    except Exception as e:
        logger.error(f"Ошибка проверки прав: user_id={user_id}, chat_id={chat.id}, error={e}")
        return False


# ─── Команды ─────────────────────────────────────────────────────────────────

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    admin = await is_group_admin(update, context)

    text = (
        "🎮 *Бот расписания игры*\n\n"
        "Я отправляю уведомления о начале и конце заданий.\n\n"
        "📋 *Команды для игроков:*\n"
        "• /schedule — расписание на сегодня\n"
        "• /week — расписание на всю неделю\n"
    )

    if admin:
        text += (
            "\n⚙️ *Команды администратора:*\n"
            "• /setchat — подключить эту группу к уведомлениям\n"
            "• /removechat — отключить эту группу\n"
            "• /addtask — добавить задание\n"
            "• /deltask `<id>` — удалить задание\n"
            "• /listtasks — все задания\n"
            "• /listchats — список подключённых групп\n"
        )

    await update.message.reply_text(text, parse_mode='Markdown')


async def schedule_today(update: Update, context: ContextTypes.DEFAULT_TYPE):
    now = datetime.now(TZ)
    weekday = now.weekday()
    tasks = db.get_tasks_for_day(weekday)
    day_names = ['Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье']

    if not tasks:
        await update.message.reply_text(
            f"📅 На *{day_names[weekday]}* заданий нет.", parse_mode='Markdown'
        )
        return

    text = f"📅 *Расписание на {day_names[weekday]}:*\n\n"
    for task in tasks:
        text += (
            f"🎯 *{task['name']}*\n"
            f"   ▶️ `{task['start_time']}` — ⏹️ `{task['end_time']}`\n"
        )
        if task['description']:
            text += f"   📝 {task['description']}\n"
        text += "\n"

    await update.message.reply_text(text, parse_mode='Markdown')


async def schedule_week(update: Update, context: ContextTypes.DEFAULT_TYPE):
    day_names = ['Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье']
    text = "📆 *Расписание на неделю:*\n\n"
    has_any = False

    for day_num, day_name in enumerate(day_names):
        tasks = db.get_tasks_for_day(day_num)
        if tasks:
            has_any = True
            text += f"━━━ *{day_name}* ━━━\n"
            for task in tasks:
                text += f"🎯 {task['name']}: `{task['start_time']}` — `{task['end_time']}`\n"
            text += "\n"

    if not has_any:
        text = "📆 Расписание пока пустое."

    await update.message.reply_text(text, parse_mode='Markdown')


async def set_chat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/setchat — подключить текущую группу к уведомлениям"""
    if not await is_group_admin(update, context):
        await update.message.reply_text("❌ Эта команда доступна только администраторам группы.")
        return

    chat = update.effective_chat
    if chat.type == 'private':
        await update.message.reply_text(
            "❌ Команду нужно вызвать *в группе*, а не в личном чате.",
            parse_mode='Markdown'
        )
        return

    chat_title = chat.title or "Без названия"
    db.register_chat(chat.id, chat_title)

    await update.message.reply_text(
        f"✅ Группа подключена к уведомлениям!\n"
        f"💬 *{chat_title}*\n"
        f"🆔 `{chat.id}`",
        parse_mode='Markdown'
    )


async def remove_chat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/removechat — отключить текущую группу от уведомлений"""
    if not await is_group_admin(update, context):
        await update.message.reply_text("❌ Эта команда доступна только администраторам группы.")
        return

    chat = update.effective_chat
    if not db.chat_is_registered(chat.id):
        await update.message.reply_text("ℹ️ Эта группа и так не подключена к уведомлениям.")
        return

    db.unregister_chat(chat.id)
    await update.message.reply_text(
        f"✅ Группа *{chat.title}* отключена от уведомлений.",
        parse_mode='Markdown'
    )


async def list_chats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/listchats — список всех подключённых групп (только суперадмин)"""
    if not is_superadmin(update.effective_user.id):
        await update.message.reply_text("❌ Эта команда доступна только создателю бота.")
        return

    chats = db.get_all_chats_full()
    if not chats:
        await update.message.reply_text("📋 Нет подключённых групп. Используй /setchat в нужной группе.")
        return

    text = f"💬 *Подключённые группы ({len(chats)}):*\n\n"
    for c in chats:
        text += f"• *{c['chat_title']}* — `{c['chat_id']}`\n"

    await update.message.reply_text(text, parse_mode='Markdown')


async def add_task(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /addtask <день> <название> <начало> <конец> [описание]
    День: пн вт ср чт пт сб вс  ИЛИ  каждый
    """
    if not await is_group_admin(update, context):
        await update.message.reply_text("❌ Эта команда доступна только администраторам.")
        return

    args = context.args
    if len(args) < 4:
        await update.message.reply_text(
            "❌ Использование:\n"
            "`/addtask <день> <название> <начало> <конец> [описание]`\n\n"
            "Примеры:\n"
            "`/addtask пн Утренний рейд 09:00 11:00`\n"
            "`/addtask каждый Ежедневный бонус 12:00 13:00 Не пропусти!`\n\n"
            "Дни: `пн вт ср чт пт сб вс` или `каждый`",
            parse_mode='Markdown'
        )
        return

    day_arg = args[0].lower()
    name = args[1]
    start_time_str = args[2]
    end_time_str = args[3]
    description = ' '.join(args[4:]) if len(args) > 4 else ''

    day_map = {
        'пн': [0], 'вт': [1], 'ср': [2], 'чт': [3],
        'пт': [4], 'сб': [5], 'вс': [6],
        'каждый': list(range(7)),
        '0': [0], '1': [1], '2': [2], '3': [3],
        '4': [4], '5': [5], '6': [6]
    }

    if day_arg not in day_map:
        await update.message.reply_text(
            "❌ Неверный день. Используй: `пн вт ср чт пт сб вс` или `каждый`",
            parse_mode='Markdown'
        )
        return

    try:
        datetime.strptime(start_time_str, '%H:%M')
        datetime.strptime(end_time_str, '%H:%M')
    except ValueError:
        await update.message.reply_text(
            "❌ Неверный формат времени. Используй `ЧЧ:ММ`, например `18:00`",
            parse_mode='Markdown'
        )
        return

    days = day_map[day_arg]
    day_names_short = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']
    added = [day_names_short[d] for d in days]

    for day in days:
        db.add_task(day, name, start_time_str, end_time_str, description)

    await update.message.reply_text(
        f"✅ Задание *{name}* добавлено!\n"
        f"📅 Дни: {', '.join(added)}\n"
        f"⏰ Время: `{start_time_str}` — `{end_time_str}`",
        parse_mode='Markdown'
    )


async def list_tasks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(update, context):
        await update.message.reply_text("❌ Эта команда доступна только администраторам.")
        return

    tasks = db.get_all_tasks()
    if not tasks:
        await update.message.reply_text("📋 Расписание пустое.")
        return

    day_names_short = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']
    text = "📋 *Все задания:*\n\n"
    for task in tasks:
        text += (
            f"[`{task['id']}`] *{task['name']}* | {day_names_short[task['day_of_week']]}\n"
            f"   ⏰ `{task['start_time']}` — `{task['end_time']}`\n"
        )
        if task['description']:
            text += f"   📝 {task['description']}\n"
        text += "\n"

    text += "Удалить: `/deltask <ID>`"
    await update.message.reply_text(text, parse_mode='Markdown')


async def delete_task(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(update, context):
        await update.message.reply_text("❌ Эта команда доступна только администраторам.")
        return

    if not context.args:
        await update.message.reply_text("❌ Укажи ID задания: `/deltask 3`", parse_mode='Markdown')
        return

    try:
        task_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ ID должен быть числом.")
        return

    task = db.get_task_by_id(task_id)
    if not task:
        await update.message.reply_text(f"❌ Задание с ID `{task_id}` не найдено.", parse_mode='Markdown')
        return

    db.delete_task(task_id)
    await update.message.reply_text(
        f"✅ Задание *{task['name']}* (ID: {task_id}) удалено.",
        parse_mode='Markdown'
    )


# ─── Запуск ──────────────────────────────────────────────────────────────────

def main():
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("schedule", schedule_today))
    app.add_handler(CommandHandler("week", schedule_week))
    app.add_handler(CommandHandler("setchat", set_chat))
    app.add_handler(CommandHandler("removechat", remove_chat))
    app.add_handler(CommandHandler("listchats", list_chats))
    app.add_handler(CommandHandler("addtask", add_task))
    app.add_handler(CommandHandler("deltask", delete_task))
    app.add_handler(CommandHandler("listtasks", list_tasks))

    # Запуск планировщика уведомлений
    scheduler = TaskScheduler(app.bot, db, TZ)
    loop = asyncio.get_event_loop()
    loop.create_task(scheduler.run())

    logger.info("Бот запущен!")
    app.run_polling(drop_pending_updates=True)


if __name__ == '__main__':
    main()

