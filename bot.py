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
from importer import parse_xlsx, parse_csv, ImportError as ImportErr
from config import BOT_TOKEN, TIMEZONE, SUPERADMIN_IDS

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

db = Database()
TZ = pytz.timezone(TIMEZONE)

DAY_NAMES_SHORT = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']
DAY_NAMES_FULL  = ['Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье']


# ─── Проверка прав ────────────────────────────────────────────────────────────

def is_superadmin(user_id: int) -> bool:
    return user_id in SUPERADMIN_IDS


async def check_admin_in_chat(bot, user_id: int, chat_id: int) -> bool:
    """Проверяет является ли user_id администратором чата chat_id."""
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return member.status in (ChatMember.ADMINISTRATOR, ChatMember.OWNER)
    except Exception as e:
        logger.error(f"Ошибка get_chat_member: user={user_id}, chat={chat_id}, err={e}")
        return False


async def is_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """
    Возвращает True если пользователь имеет права администратора:
    - суперадмин (из config.py) — везде
    - верифицированный админ группы (из БД) — в личке и в группах
    - администратор/создатель группы — в самой группе
    """
    user_id = update.effective_user.id

    if is_superadmin(user_id):
        return True

    # Верифицированный администратор — может управлять из лички
    if db.is_known_group_admin(user_id):
        return True

    chat = update.effective_chat
    if chat.type == 'private':
        return False

    # Проверяем статус в текущей группе
    is_grp_admin = await check_admin_in_chat(context.bot, user_id, chat.id)
    logger.info(f"Проверка прав в группе: user={user_id}, chat={chat.id}, result={is_grp_admin}")
    return is_grp_admin


# ─── Команды ─────────────────────────────────────────────────────────────────

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    admin = await is_admin(update, context)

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
            "• /setchat — подключить эту группу\n"
            "• /removechat — отключить эту группу\n"
            "• /addtask — добавить задание\n"
            "• /deltask `<id>` — удалить задание\n"
            "• /listtasks — все задания\n"
            "• /cleartasks — очистить всё расписание\n"
            "• /listchats — подключённые группы\n\n"
            "📥 *Загрузка расписания из файла:*\n"
            "Просто пришли мне файл `.xlsx` или `.csv` — я загружу расписание автоматически.\n"
            "Используй /template чтобы скачать шаблон таблицы."
        )

    await update.message.reply_text(text, parse_mode='Markdown')


async def schedule_today(update: Update, context: ContextTypes.DEFAULT_TYPE):
    now = datetime.now(TZ)
    weekday = now.weekday()
    tasks = db.get_tasks_for_day(weekday)

    if not tasks:
        await update.message.reply_text(
            f"📅 На *{DAY_NAMES_FULL[weekday]}* заданий нет.", parse_mode='Markdown'
        )
        return

    text = f"📅 *Расписание на {DAY_NAMES_FULL[weekday]}:*\n\n"
    for task in tasks:
        overnight = task['end_time'] < task['start_time']
        text += (
            f"🎯 *{task['name']}*\n"
            f"   ▶️ `{task['start_time']}` — ⏹️ `{task['end_time']}`"
            + (" *(до след. дня)*" if overnight else "") + "\n"
        )
        if task['description']:
            text += f"   📝 {task['description']}\n"
        text += "\n"

    await update.message.reply_text(text, parse_mode='Markdown')


async def schedule_week(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = "📆 *Расписание на неделю:*\n\n"
    has_any = False

    for day_num, day_name in enumerate(DAY_NAMES_FULL):
        tasks = db.get_tasks_for_day(day_num)
        if tasks:
            has_any = True
            text += f"━━━ *{day_name}* ━━━\n"
            for task in tasks:
                overnight = task['end_time'] < task['start_time']
                text += f"🎯 {task['name']}: `{task['start_time']}` — `{task['end_time']}`"
                if overnight:
                    text += " *(до след. дня)*"
                text += "\n"
            text += "\n"

    if not has_any:
        text = "📆 Расписание пока пустое."

    await update.message.reply_text(text, parse_mode='Markdown')


async def set_chat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Эта команда доступна только администраторам.")
        return

    chat = update.effective_chat
    if chat.type == 'private':
        await update.message.reply_text(
            "❌ Команду /setchat нужно вызвать *в группе*, не в личном чате.\n"
            "Зайди в нужную группу и напиши там `/setchat`.",
            parse_mode='Markdown'
        )
        return

    chat_title = chat.title or "Без названия"
    db.register_chat(chat.id, chat_title)

    # Запоминаем вызвавшего как известного админа
    user = update.effective_user
    db.register_group_admin(user.id, user.username or '', user.full_name or '')

    await update.message.reply_text(
        f"✅ Группа подключена к уведомлениям!\n"
        f"💬 *{chat_title}*\n"
        f"🆔 `{chat.id}`\n\n"
        f"Теперь ты можешь управлять расписанием прямо из личного чата со мной.",
        parse_mode='Markdown'
    )


async def remove_chat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Эта команда доступна только администраторам.")
        return

    chat = update.effective_chat
    if chat.type == 'private':
        await update.message.reply_text(
            "❌ Команду /removechat нужно вызвать *в группе*.", parse_mode='Markdown'
        )
        return

    if not db.chat_is_registered(chat.id):
        await update.message.reply_text("ℹ️ Эта группа не подключена к уведомлениям.")
        return

    db.unregister_chat(chat.id)
    await update.message.reply_text(
        f"✅ Группа *{chat.title}* отключена от уведомлений.", parse_mode='Markdown'
    )


async def list_chats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_superadmin(update.effective_user.id):
        await update.message.reply_text("❌ Эта команда доступна только создателю бота.")
        return

    chats = db.get_all_chats_full()
    if not chats:
        await update.message.reply_text("📋 Нет подключённых групп.")
        return

    text = f"💬 *Подключённые группы ({len(chats)}):*\n\n"
    for c in chats:
        text += f"• *{c['chat_title']}* — `{c['chat_id']}`\n"

    await update.message.reply_text(text, parse_mode='Markdown')


async def add_task(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /addtask <день> <название> <начало> <конец> [описание]
    """
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Эта команда доступна только администраторам.")
        return

    args = context.args
    if len(args) < 4:
        await update.message.reply_text(
            "❌ Использование:\n"
            "`/addtask <день> <название> <начало> <конец> [описание]`\n\n"
            "Примеры:\n"
            "`/addtask пн Утренний рейд 09:00 11:00`\n"
            "`/addtask сб Ночной турнир 22:30 02:30 Через полночь!`\n"
            "`/addtask каждый Ежедневный бонус 12:00 13:00`\n\n"
            "Дни: `пн вт ср чт пт сб вс` или `каждый`",
            parse_mode='Markdown'
        )
        return

    day_arg = args[0].lower()
    name = args[1]
    start_time_str = args[2]
    end_time_str = args[3]
    description = ' '.join(args[4:]) if len(args) > 4 else ''

    from importer import DAY_MAP, EVERY_DAY_ALIASES
    if day_arg in EVERY_DAY_ALIASES:
        days = list(range(7))
    elif day_arg in DAY_MAP:
        days = [DAY_MAP[day_arg]]
    else:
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

    added = [DAY_NAMES_SHORT[d] for d in days]
    for day in days:
        db.add_task(day, name, start_time_str, end_time_str, description)

    overnight = end_time_str < start_time_str
    await update.message.reply_text(
        f"✅ Задание *{name}* добавлено!\n"
        f"📅 Дни: {', '.join(added)}\n"
        f"⏰ Время: `{start_time_str}` — `{end_time_str}`"
        + (" *(до следующего дня)*" if overnight else ""),
        parse_mode='Markdown'
    )


async def list_tasks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Эта команда доступна только администраторам.")
        return

    tasks = db.get_all_tasks()
    if not tasks:
        await update.message.reply_text("📋 Расписание пустое.")
        return

    text = "📋 *Все задания:*\n\n"
    for task in tasks:
        overnight = task['end_time'] < task['start_time']
        text += (
            f"[`{task['id']}`] *{task['name']}* | {DAY_NAMES_SHORT[task['day_of_week']]}\n"
            f"   ⏰ `{task['start_time']}` — `{task['end_time']}`"
            + (" *(до след. дня)*" if overnight else "") + "\n"
        )
        if task['description']:
            text += f"   📝 {task['description']}\n"
        text += "\n"

    text += "Удалить: `/deltask <ID>`\nОчистить всё: `/cleartasks`"
    await update.message.reply_text(text, parse_mode='Markdown')


async def delete_task(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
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
        f"✅ Задание *{task['name']}* (ID: {task_id}) удалено.", parse_mode='Markdown'
    )


async def clear_tasks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Эта команда доступна только администраторам.")
        return

    db.clear_all_tasks()
    await update.message.reply_text("🗑️ Всё расписание очищено.")


async def send_template(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Отправить шаблон Excel для заполнения расписания"""
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Эта команда доступна только администраторам.")
        return

    try:
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment
        import io

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Расписание"

        # Заголовки
        headers = ['День', 'Название задания', 'Начало', 'Конец', 'Описание']
        header_fill = PatternFill(start_color="2E1A6E", end_color="2E1A6E", fill_type="solid")
        header_font = Font(color="FFFFFF", bold=True)

        for col, header in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col, value=header)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal='center')

        # Примеры данных
        examples = [
            ['пн', 'Утренний рейд', '09:00', '11:00', ''],
            ['вт', 'Сбор ресурсов', '14:00', '16:00', 'Не забудьте инвентарь'],
            ['ср', 'Клановая битва', '19:00', '21:00', ''],
            ['пт', 'Турнир', '19:00', '22:00', 'Финальный этап'],
            ['сб', 'Ночной рейд', '22:30', '02:30', 'Задание через полночь'],
            ['вс', 'Воскресный бонус', '12:00', '14:00', ''],
            ['каждый', 'Ежедневный бонус', '12:00', '12:30', 'Не пропусти!'],
        ]

        example_fill = PatternFill(start_color="1A1040", end_color="1A1040", fill_type="solid")
        example_font = Font(color="C8C0FF")

        for row_idx, row_data in enumerate(examples, 2):
            for col_idx, value in enumerate(row_data, 1):
                cell = ws.cell(row=row_idx, column=col_idx, value=value)
                cell.fill = example_fill
                cell.font = example_font

        # Ширина колонок
        ws.column_dimensions['A'].width = 12
        ws.column_dimensions['B'].width = 25
        ws.column_dimensions['C'].width = 10
        ws.column_dimensions['D'].width = 10
        ws.column_dimensions['E'].width = 30

        # Лист с подсказками
        ws2 = wb.create_sheet("Подсказки")
        tips = [
            ["Допустимые значения для колонки 'День':"],
            ["пн, вт, ср, чт, пт, сб, вс"],
            ["каждый — задание на каждый день"],
            [""],
            ["Формат времени: ЧЧ:ММ (например 09:00, 22:30)"],
            [""],
            ["Задания через полночь:"],
            ["Если конец < начала — бот сам поймёт что задание идёт до следующего дня"],
            ["Пример: начало 22:30, конец 02:30 = суббота вечер → воскресенье ночь"],
        ]
        for row in tips:
            ws2.append(row)

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)

        await update.message.reply_document(
            document=buf,
            filename="schedule_template.xlsx",
            caption=(
                "📊 *Шаблон расписания*\n\n"
                "1. Заполни таблицу своими заданиями\n"
                "2. Пришли мне файл обратно\n"
                "3. Я загружу расписание автоматически\n\n"
                "Лист *Подсказки* содержит инструкции."
            ),
            parse_mode='Markdown'
        )
    except Exception as e:
        logger.error(f"Ошибка создания шаблона: {e}")
        await update.message.reply_text("❌ Не удалось создать шаблон.")


async def my_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/mygroup <ID группы> — верифицировать себя как администратора группы."""
    user_id = update.effective_user.id

    if update.effective_chat.type != 'private':
        await update.message.reply_text(
            "ℹ️ Команда /mygroup предназначена для личного чата.\n"
            "Напиши мне в личку: `/mygroup <ID группы>`",
            parse_mode='Markdown'
        )
        return

    if not context.args:
        await update.message.reply_text(
            "❌ Укажи ID группы:\n`/mygroup -1001234567890`\n\n"
            "Узнать ID группы: добавь меня в группу и напиши там `/chatid`",
            parse_mode='Markdown'
        )
        return

    try:
        chat_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text(
            "❌ Неверный формат ID. Пример: `/mygroup -1001234567890`",
            parse_mode='Markdown'
        )
        return

    if not db.chat_is_registered(chat_id):
        await update.message.reply_text(
            "❌ Группа с таким ID не подключена к боту.\n\n"
            "Сначала добавь меня в группу и напиши там `/setchat`.",
            parse_mode='Markdown'
        )
        return

    await update.message.reply_text("⏳ Проверяю права в группе...")

    is_grp_admin = await check_admin_in_chat(context.bot, user_id, chat_id)
    if not is_grp_admin:
        await update.message.reply_text(
            "❌ Ты не являешься администратором этой группы.\n"
            "Права проверяются в реальном времени через Telegram."
        )
        return

    try:
        chat_info = await context.bot.get_chat(chat_id)
        chat_title = chat_info.title or str(chat_id)
    except Exception:
        chat_title = str(chat_id)

    user = update.effective_user
    db.register_group_admin(user_id, user.username or '', user.full_name or '')

    await update.message.reply_text(
        f"✅ *Верификация прошла успешно!*\n\n"
        f"Ты подтверждён как администратор группы *{chat_title}*.\n\n"
        f"Теперь можешь управлять расписанием из этого чата:\n"
        f"• /addtask — добавить задание\n"
        f"• /listtasks — посмотреть расписание\n"
        f"• /cleartasks — очистить расписание\n"
        f"• /template — скачать шаблон Excel\n"
        f"• Или просто пришли файл `.xlsx` / `.csv`",
        parse_mode='Markdown'
    )


async def unlink(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/unlink — отвязать себя от управления из лички."""
    user_id = update.effective_user.id
    if db.is_known_group_admin(user_id):
        db.remove_group_admin(user_id)
        await update.message.reply_text("✅ Твои права администратора в личном чате отозваны.")
    else:
        await update.message.reply_text("ℹ️ У тебя нет активных прав в личном чате.")


async def chat_id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/chatid — показать ID текущего чата."""
    chat = update.effective_chat
    text = f"🆔 ID этого чата: `{chat.id}`"
    if chat.title:
        text = f"💬 *{chat.title}*\n" + text
    await update.message.reply_text(text, parse_mode='Markdown')


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик загрузки файлов Excel/CSV"""
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Загружать расписание могут только администраторы.")
        return

    doc = update.message.document
    if not doc:
        return

    filename = doc.file_name or ''
    is_xlsx = filename.lower().endswith('.xlsx')
    is_csv = filename.lower().endswith('.csv')

    if not is_xlsx and not is_csv:
        await update.message.reply_text(
            "❌ Поддерживаются только файлы `.xlsx` и `.csv`.\n"
            "Используй /template чтобы скачать шаблон.",
            parse_mode='Markdown'
        )
        return

    await update.message.reply_text("⏳ Читаю файл...")

    try:
        file = await context.bot.get_file(doc.file_id)
        file_bytes = await file.download_as_bytearray()
        file_bytes = bytes(file_bytes)

        if is_xlsx:
            tasks, errors = parse_xlsx(file_bytes)
        else:
            tasks, errors = parse_csv(file_bytes)

    except ImportErr as e:
        await update.message.reply_text(f"❌ Ошибка чтения файла:\n{e}")
        return
    except Exception as e:
        logger.error(f"Ошибка обработки файла: {e}")
        await update.message.reply_text(f"❌ Не удалось обработать файл: {e}")
        return

    if not tasks and errors:
        error_text = "\n".join(f"• {e}" for e in errors[:10])
        await update.message.reply_text(
            f"❌ Файл не содержит корректных заданий.\n\n*Ошибки:*\n{error_text}",
            parse_mode='Markdown'
        )
        return

    # Заменяем расписание
    db.clear_all_tasks()
    for task in tasks:
        db.add_task(
            task['day_of_week'], task['name'],
            task['start_time'], task['end_time'], task['description']
        )

    # Формируем отчёт
    text = f"✅ *Расписание загружено!*\n\nДобавлено заданий: *{len(tasks)}*\n\n"

    # Группируем по дням для отчёта
    by_day = {}
    for t in tasks:
        d = t['day_of_week']
        by_day.setdefault(d, []).append(t)

    for day_num in sorted(by_day.keys()):
        text += f"*{DAY_NAMES_SHORT[day_num]}:*\n"
        for t in by_day[day_num]:
            text += f"  • {t['name']} `{t['start_time']}–{t['end_time']}`\n"

    if errors:
        text += f"\n⚠️ *Пропущено строк с ошибками: {len(errors)}*\n"
        for e in errors[:5]:
            text += f"• {e}\n"
        if len(errors) > 5:
            text += f"• ...и ещё {len(errors)-5}\n"

    await update.message.reply_text(text, parse_mode='Markdown')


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
    app.add_handler(CommandHandler("cleartasks", clear_tasks))
    app.add_handler(CommandHandler("template", send_template))
    app.add_handler(CommandHandler("mygroup", my_group))
    app.add_handler(CommandHandler("unlink", unlink))
    app.add_handler(CommandHandler("chatid", chat_id_cmd))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))

    scheduler = TaskScheduler(app.bot, db, TZ)
    loop = asyncio.get_event_loop()
    loop.create_task(scheduler.run())

    logger.info("Бот запущен!")
    app.run_polling(drop_pending_updates=True)


if __name__ == '__main__':
    main()
