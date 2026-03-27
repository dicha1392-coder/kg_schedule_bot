import logging
import asyncio
from datetime import datetime, date, timedelta

import pytz
from telegram import Update, Bot, ChatMember, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, ContextTypes,
    MessageHandler, CallbackQueryHandler, filters, ConversationHandler
)

from database import Database
from scheduler import TaskScheduler
from oe_templates import (
    WEEK1_DEFAULT, WEEK2_4_DEFAULT, TASK_TYPES, ALL_TASK_TYPES,
    calc_schedule, format_schedule_preview, parse_task_order
)
from importer import parse_xlsx, parse_csv, ImportError as ImportErr
from config import BOT_TOKEN, TIMEZONE, SUPERADMIN_IDS

logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)

db = Database()
DEFAULT_TZ = pytz.timezone(TIMEZONE)

DAY_NAMES_SHORT = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']
DAY_NAMES_FULL  = ['Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье']

# ConversationHandler states
(OE_WEEK, OE_TIMEZONE, OE_START_DATE, OE_START_TIME,
 OE_ORDER_W1, OE_ORDER_W24, OE_CONFIRM) = range(7)

# Популярные часовые пояса
TZ_CHOICES = [
    ('🇷🇺 Москва UTC+3',      'Europe/Moscow'),
    ('🇷🇺 Екатеринбург UTC+5', 'Asia/Yekaterinburg'),
    ('🇷🇺 Новосибирск UTC+7',  'Asia/Novosibirsk'),
    ('🇷🇺 Владивосток UTC+10', 'Asia/Vladivostok'),
    ('🇰🇿 Алматы UTC+5',      'Asia/Almaty'),
    ('🇺🇦 Киев UTC+2/+3',     'Europe/Kiev'),
    ('🇧🇾 Минск UTC+3',       'Europe/Minsk'),
    ('🇺🇿 Ташкент UTC+5',     'Asia/Tashkent'),
    ('🌍 Другой (ввести)',     'custom'),
]


# ─── Проверка прав ────────────────────────────────────────────────────────────

def is_superadmin(user_id: int) -> bool:
    return user_id in SUPERADMIN_IDS


async def check_admin_in_chat(bot, user_id: int, chat_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return member.status in (ChatMember.ADMINISTRATOR, ChatMember.OWNER)
    except Exception as e:
        logger.error(f"get_chat_member error: user={user_id} chat={chat_id} err={e}")
        return False


async def is_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user_id = update.effective_user.id
    if is_superadmin(user_id):
        return True
    if db.is_known_group_admin(user_id):
        return True
    chat = update.effective_chat
    if chat.type == 'private':
        return False
    is_grp = await check_admin_in_chat(context.bot, user_id, chat.id)
    logger.info(f"Admin check: user={user_id} chat={chat.id} result={is_grp}")
    return is_grp


def get_chat_tz(chat_id: int):
    chat = db.get_chat(chat_id)
    if chat and chat.get('timezone'):
        try:
            return pytz.timezone(chat['timezone'])
        except Exception:
            pass
    return DEFAULT_TZ


# ─── /start ──────────────────────────────────────────────────────────────────

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    admin = await is_admin(update, context)
    text = (
        "🎮 *Бот расписания Kingdom Guard*\n\n"
        "Автоматические уведомления о начале и конце заданий ОЭ.\n\n"
        "📋 *Игрокам:*\n"
        "• /schedule — расписание на сегодня\n"
        "• /week — расписание на неделю\n"
    )
    if admin:
        text += (
            "\n⚙️ *Администраторам:*\n"
            "• /setup — ⭐ настроить ОЭ для альянса\n"
            "• /setchat — подключить группу к уведомлениям\n"
            "• /addtask — добавить задание вручную\n"
            "• /listtasks — все задания\n"
            "• /cleartasks — очистить расписание\n"
            "• /template — скачать шаблон Excel\n"
            "• /mygroup — верифицировать права из лички\n"
            "• /chatid — узнать ID чата\n\n"
            "Или просто пришли файл `.xlsx` / `.csv`"
        )
    await update.message.reply_text(text, parse_mode='Markdown')


# ─── Просмотр расписания ──────────────────────────────────────────────────────

async def schedule_today(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    tz = get_chat_tz(chat_id)
    now = datetime.now(tz)
    weekday = now.weekday()
    tasks = db.get_tasks_for_day(chat_id, weekday)

    if not tasks:
        await update.message.reply_text(
            f"📅 На *{DAY_NAMES_FULL[weekday]}* заданий нет.", parse_mode='Markdown'
        )
        return

    text = f"📅 *{DAY_NAMES_FULL[weekday]}* — расписание:\n\n"
    for task in tasks:
        overnight = task['end_time'] < task['start_time']
        text += f"🎯 *{task['name']}* `{task['start_time']}` — `{task['end_time']}`"
        if overnight:
            text += " *(→ след. день)*"
        text += "\n"
        if task['description']:
            text += f"   📝 {task['description']}\n"
    await update.message.reply_text(text, parse_mode='Markdown')


async def schedule_week(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    text = "📆 *Расписание на неделю:*\n\n"
    has_any = False
    for day_num, day_name in enumerate(DAY_NAMES_FULL):
        tasks = db.get_tasks_for_day(chat_id, day_num)
        if tasks:
            has_any = True
            text += f"━━━ *{day_name}* ━━━\n"
            for t in tasks:
                overnight = t['end_time'] < t['start_time']
                text += f"• {t['name']}: `{t['start_time']}` — `{t['end_time']}`"
                if overnight:
                    text += " *(→ след.)*"
                text += "\n"
            text += "\n"
    if not has_any:
        text = "📆 Расписание пока пустое. Используй /setup для настройки ОЭ."
    await update.message.reply_text(text, parse_mode='Markdown')


# ─── /setup — мастер настройки ОЭ ────────────────────────────────────────────

async def setup_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return ConversationHandler.END

    chat_id = update.effective_chat.id
    context.user_data['setup_chat_id'] = chat_id

    # Регистрируем чат если ещё не зарегистрирован
    if not db.chat_is_registered(chat_id):
        title = update.effective_chat.title or str(chat_id)
        db.register_chat(chat_id, title)

    keyboard = [
        [InlineKeyboardButton("📅 Настроить ОЭ (1 неделя + 2-4)", callback_data='oe_full')],
        [InlineKeyboardButton("📅 Только недели 2-4 (повторяющиеся)", callback_data='oe_w24')],
    ]
    await update.message.reply_text(
        "⚙️ *Настройка расписания ОЭ*\n\n"
        "Что настраиваем?",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode='Markdown'
    )
    return OE_WEEK


async def setup_week_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    context.user_data['oe_mode'] = query.data  # 'oe_full' или 'oe_w24'

    # Кнопки часовых поясов
    keyboard = []
    for label, tz_val in TZ_CHOICES:
        keyboard.append([InlineKeyboardButton(label, callback_data=f'tz_{tz_val}')])

    await query.edit_message_text(
        "🌍 *Часовой пояс альянса*\n\nВыбери свой часовой пояс:",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode='Markdown'
    )
    return OE_TIMEZONE


async def setup_tz_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    tz_val = query.data.replace('tz_', '')

    if tz_val == 'custom':
        await query.edit_message_text(
            "🌍 Введи название часового пояса вручную.\n\n"
            "Примеры: `Asia/Bangkok`, `Europe/Berlin`, `America/New_York`\n\n"
            "Список: https://en.wikipedia.org/wiki/List_of_tz_database_time_zones",
            parse_mode='Markdown'
        )
        context.user_data['awaiting_custom_tz'] = True
        return OE_TIMEZONE

    context.user_data['oe_timezone'] = tz_val
    context.user_data['awaiting_custom_tz'] = False
    return await _ask_start_date(query, context)


async def setup_tz_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка ручного ввода часового пояса"""
    if not context.user_data.get('awaiting_custom_tz'):
        return OE_TIMEZONE

    tz_input = update.message.text.strip()
    try:
        pytz.timezone(tz_input)
    except Exception:
        await update.message.reply_text(
            f"❌ Неверный часовой пояс: `{tz_input}`\n\n"
            "Попробуй снова или используй формат `Continent/City`.",
            parse_mode='Markdown'
        )
        return OE_TIMEZONE

    context.user_data['oe_timezone'] = tz_input
    context.user_data['awaiting_custom_tz'] = False

    class FakeQuery:
        async def edit_message_text(self, *a, **kw): pass
        message = update.message

    return await _ask_start_date(update.message, context, use_reply=True)


async def _ask_start_date(msg_or_query, context, use_reply=False):
    text = (
        "📅 *Дата начала ОЭ*\n\n"
        "Введи дату начала первой недели ОЭ в формате `ДД.ММ.ГГГГ`\n\n"
        "Например: `07.04.2025`"
    )
    if use_reply:
        await msg_or_query.reply_text(text, parse_mode='Markdown')
    else:
        await msg_or_query.edit_message_text(text, parse_mode='Markdown')
    return OE_START_DATE


async def setup_start_date(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    try:
        oe_date = datetime.strptime(text, '%d.%m.%Y').date()
    except ValueError:
        await update.message.reply_text(
            "❌ Неверный формат даты. Используй `ДД.ММ.ГГГГ`, например `07.04.2025`",
            parse_mode='Markdown'
        )
        return OE_START_DATE

    context.user_data['oe_start_date'] = oe_date.isoformat()
    await update.message.reply_text(
        "⏰ *Время начала первого задания*\n\n"
        "Введи время старта первого задания каждого дня в формате `ЧЧ:ММ`\n\n"
        "Например: `19:00` или `14:30`",
        parse_mode='Markdown'
    )
    return OE_START_TIME


async def setup_start_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    try:
        datetime.strptime(text, '%H:%M')
    except ValueError:
        await update.message.reply_text(
            "❌ Неверный формат. Используй `ЧЧ:ММ`, например `19:00`",
            parse_mode='Markdown'
        )
        return OE_START_TIME

    context.user_data['oe_start_time'] = text
    mode = context.user_data.get('oe_mode', 'oe_full')

    if mode == 'oe_full':
        await update.message.reply_text(
            "🗓️ *Порядок заданий — Неделя 1* (7 заданий)\n\n"
            "По умолчанию:\n"
            f"`{' '.join(WEEK1_DEFAULT)}`\n\n"
            "Чтобы принять — напиши `ок`\n"
            "Чтобы изменить — напиши свой порядок через пробел:\n"
            "`Башни Титаны Башни Стражи Титаны Стражи Золото`\n\n"
            "Сокращения: Б=Башни, С=Стражи, Т=Титаны, П=ПВП, З=Золото",
            parse_mode='Markdown'
        )
        return OE_ORDER_W1
    else:
        context.user_data['oe_order_w1'] = None
        return await _ask_order_w24(update, context)


async def setup_order_w1(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if text.lower() in ('ок', 'ok', 'ок.', 'да', '+'):
        context.user_data['oe_order_w1'] = WEEK1_DEFAULT[:]
    else:
        order, err = parse_task_order(text, week=1)
        if err:
            await update.message.reply_text(f"❌ {err}", parse_mode='Markdown')
            return OE_ORDER_W1
        context.user_data['oe_order_w1'] = order

    return await _ask_order_w24(update, context)


async def _ask_order_w24(update, context):
    await update.message.reply_text(
        "🗓️ *Порядок заданий — Недели 2-4* (9 заданий)\n\n"
        "По умолчанию:\n"
        f"`{' '.join(WEEK2_4_DEFAULT)}`\n\n"
        "Чтобы принять — напиши `ок`\n"
        "Чтобы изменить — напиши свой порядок:\n"
        "`Башни Титаны Башни Стражи ПВП Титаны Стражи ПВП Золото`\n\n"
        "Сокращения: Б=Башни, С=Стражи, Т=Титаны, П=ПВП, З=Золото",
        parse_mode='Markdown'
    )
    return OE_ORDER_W24


async def setup_order_w24(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if text.lower() in ('ок', 'ok', 'ок.', 'да', '+'):
        context.user_data['oe_order_w24'] = WEEK2_4_DEFAULT[:]
    else:
        order, err = parse_task_order(text, week=2)
        if err:
            await update.message.reply_text(f"❌ {err}", parse_mode='Markdown')
            return OE_ORDER_W24
        context.user_data['oe_order_w24'] = order

    return await _show_confirm(update, context)


async def _show_confirm(update, context):
    ud = context.user_data
    start_time = ud['oe_start_time']
    tz = ud.get('oe_timezone', 'Europe/Moscow')
    oe_date = ud.get('oe_start_date', '?')
    mode = ud.get('oe_mode', 'oe_full')
    order_w1 = ud.get('oe_order_w1')
    order_w24 = ud['oe_order_w24']

    text = f"✅ *Подтверждение настройки ОЭ*\n\n"
    text += f"🌍 Часовой пояс: `{tz}`\n"
    text += f"📅 Дата начала ОЭ: `{oe_date}`\n"
    text += f"⏰ Старт каждого дня: `{start_time}`\n\n"

    if order_w1:
        text += format_schedule_preview(start_time, order_w1, "Неделя 1 (каждый день)") + "\n"
    text += format_schedule_preview(start_time, order_w24, "Недели 2-4 (каждый день)")

    keyboard = [
        [InlineKeyboardButton("✅ Применить", callback_data='oe_apply')],
        [InlineKeyboardButton("❌ Отмена", callback_data='oe_cancel')],
    ]
    await update.message.reply_text(
        text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode='Markdown'
    )
    return OE_CONFIRM


async def setup_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == 'oe_cancel':
        await query.edit_message_text("❌ Настройка отменена.")
        return ConversationHandler.END

    # Применяем настройки
    ud = context.user_data
    chat_id = ud['setup_chat_id']
    start_time = ud['oe_start_time']
    tz = ud.get('oe_timezone', 'Europe/Moscow')
    oe_date_str = ud.get('oe_start_date')
    order_w1 = ud.get('oe_order_w1')
    order_w24 = ud['oe_order_w24']
    mode = ud.get('oe_mode', 'oe_full')

    # Обновляем настройки чата
    db.update_chat_timezone(chat_id, tz)
    if oe_date_str:
        db.update_oe_start(chat_id, oe_date_str)

    # Очищаем старое расписание
    db.clear_tasks(chat_id)

    # Генерируем задания для каждого дня недели
    # Неделя 1 — все дни одинаковые
    if order_w1 and mode == 'oe_full':
        w1_tasks = calc_schedule(start_time, order_w1)
        for day in range(7):
            for t in w1_tasks:
                db.add_task(chat_id, day, t['name'], t['start_time'], t['end_time'])

    # Недели 2-4 — сохраняем как "базовое" расписание (пн-вс)
    # В текущей архитектуре расписание одно на все недели
    # Для недели 2-4 перезаписываем
    if mode == 'oe_w24' or (mode == 'oe_full'):
        if mode == 'oe_w24':
            db.clear_tasks(chat_id)
        w24_tasks = calc_schedule(start_time, order_w24)
        # Если full — задания недели 1 уже записаны, 2-4 будут применены
        # после ручного переключения через /nextweek
        # Сохраняем как отдельные настройки
        db.update_chat_timezone(chat_id, tz)
        # Для простоты: сохраняем w24 как текущее расписание если только w24
        if mode == 'oe_w24':
            for day in range(7):
                for t in w24_tasks:
                    db.add_task(chat_id, day, t['name'], t['start_time'], t['end_time'])

    count = len(db.get_all_tasks(chat_id))
    await query.edit_message_text(
        f"✅ *Расписание ОЭ применено!*\n\n"
        f"Добавлено: *{count}* записей\n"
        f"Часовой пояс: `{tz}`\n\n"
        f"Используй /week чтобы проверить расписание.\n\n"
        f"⚠️ Чтобы переключиться на расписание недель 2-4 — запусти /setup снова и выбери 'Только недели 2-4'.",
        parse_mode='Markdown'
    )
    return ConversationHandler.END


async def setup_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("❌ Настройка отменена.")
    return ConversationHandler.END


# ─── Ручное управление заданиями ──────────────────────────────────────────────

async def set_chat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return
    chat = update.effective_chat
    if chat.type == 'private':
        await update.message.reply_text(
            "❌ Команду /setchat нужно вызвать *в группе*.", parse_mode='Markdown'
        )
        return
    title = chat.title or str(chat.id)
    db.register_chat(chat.id, title)
    user = update.effective_user
    db.register_group_admin(user.id, user.username or '', user.full_name or '')
    await update.message.reply_text(
        f"✅ Группа *{title}* подключена!\n"
        f"🆔 `{chat.id}`\n\n"
        f"Теперь можешь управлять из личного чата со мной.",
        parse_mode='Markdown'
    )


async def remove_chat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return
    chat = update.effective_chat
    if chat.type == 'private':
        await update.message.reply_text("❌ Вызови /removechat в группе.")
        return
    if not db.chat_is_registered(chat.id):
        await update.message.reply_text("ℹ️ Группа не подключена.")
        return
    db.unregister_chat(chat.id)
    await update.message.reply_text(f"✅ Группа отключена.")


async def add_task(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return

    chat_id = update.effective_chat.id
    args = context.args
    if len(args) < 4:
        await update.message.reply_text(
            "❌ `/addtask <день> <название> <начало> <конец> [описание]`\n\n"
            "Пример: `/addtask пн Башни 19:00 21:30`\n"
            "Дни: пн вт ср чт пт сб вс | каждый",
            parse_mode='Markdown'
        )
        return

    from importer import DAY_MAP, EVERY_DAY_ALIASES
    day_arg = args[0].lower()
    name = args[1]
    start_str, end_str = args[2], args[3]
    desc = ' '.join(args[4:]) if len(args) > 4 else ''

    if day_arg in EVERY_DAY_ALIASES:
        days = list(range(7))
    elif day_arg in DAY_MAP:
        days = [DAY_MAP[day_arg]]
    else:
        await update.message.reply_text("❌ Неверный день. Используй: пн вт ср чт пт сб вс или каждый")
        return

    try:
        datetime.strptime(start_str, '%H:%M')
        datetime.strptime(end_str, '%H:%M')
    except ValueError:
        await update.message.reply_text("❌ Неверный формат времени. Используй ЧЧ:ММ")
        return

    for day in days:
        db.add_task(chat_id, day, name, start_str, end_str, desc)

    overnight = end_str < start_str
    added = [DAY_NAMES_SHORT[d] for d in days]
    await update.message.reply_text(
        f"✅ *{name}* добавлено!\n"
        f"📅 {', '.join(added)} | `{start_str}` — `{end_str}`"
        + (" *(до след. дня)*" if overnight else ""),
        parse_mode='Markdown'
    )


async def list_tasks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return
    chat_id = update.effective_chat.id
    tasks = db.get_all_tasks(chat_id)
    if not tasks:
        await update.message.reply_text("📋 Расписание пустое. Используй /setup")
        return
    text = "📋 *Расписание:*\n\n"
    for t in tasks:
        overnight = t['end_time'] < t['start_time']
        text += f"[`{t['id']}`] *{t['name']}* {DAY_NAMES_SHORT[t['day_of_week']]} `{t['start_time']}–{t['end_time']}`"
        if overnight: text += " *(→)*"
        text += "\n"
    text += "\nУдалить: `/deltask <ID>`"
    await update.message.reply_text(text, parse_mode='Markdown')


async def delete_task(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return
    if not context.args:
        await update.message.reply_text("❌ `/deltask <ID>`", parse_mode='Markdown')
        return
    try:
        task_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ ID должен быть числом.")
        return
    task = db.get_task_by_id(task_id)
    if not task:
        await update.message.reply_text(f"❌ Задание ID `{task_id}` не найдено.", parse_mode='Markdown')
        return
    db.delete_task(task_id)
    await update.message.reply_text(f"✅ *{task['name']}* удалено.", parse_mode='Markdown')


async def clear_tasks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return
    db.clear_tasks(update.effective_chat.id)
    await update.message.reply_text("🗑️ Расписание очищено.")


async def chat_id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    text = f"🆔 ID чата: `{chat.id}`"
    if chat.title:
        text = f"💬 *{chat.title}*\n" + text
    await update.message.reply_text(text, parse_mode='Markdown')


async def my_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if update.effective_chat.type != 'private':
        await update.message.reply_text(
            "ℹ️ Используй /mygroup в личном чате с ботом.\n"
            "Напиши: `/mygroup <ID группы>`",
            parse_mode='Markdown'
        )
        return
    if not context.args:
        await update.message.reply_text(
            "❌ Укажи ID группы:\n`/mygroup -1001234567890`\n\n"
            "Узнать ID: напиши /chatid в группе.",
            parse_mode='Markdown'
        )
        return
    try:
        chat_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Неверный формат ID.")
        return
    if not db.chat_is_registered(chat_id):
        await update.message.reply_text(
            "❌ Эта группа не подключена к боту.\n"
            "Сначала добавь меня в группу и напиши там /setchat."
        )
        return
    await update.message.reply_text("⏳ Проверяю права...")
    if not await check_admin_in_chat(context.bot, user_id, chat_id):
        await update.message.reply_text("❌ Ты не администратор этой группы.")
        return
    try:
        chat_info = await context.bot.get_chat(chat_id)
        title = chat_info.title or str(chat_id)
    except Exception:
        title = str(chat_id)
    user = update.effective_user
    db.register_group_admin(user_id, user.username or '', user.full_name or '')
    await update.message.reply_text(
        f"✅ *Верифицирован как администратор*\n\n"
        f"Группа: *{title}*\n\n"
        f"Теперь можешь управлять расписанием из лички:\n"
        f"• /setup — настроить ОЭ\n"
        f"• /listtasks — посмотреть расписание\n"
        f"• /template — шаблон Excel",
        parse_mode='Markdown'
    )


async def unlink(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if db.is_known_group_admin(user_id):
        db.remove_group_admin(user_id)
        await update.message.reply_text("✅ Права в личном чате отозваны.")
    else:
        await update.message.reply_text("ℹ️ Нет активных прав в личном чате.")


async def list_chats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_superadmin(update.effective_user.id):
        await update.message.reply_text("❌ Только для создателя бота.")
        return
    chats = db.get_all_chats()
    if not chats:
        await update.message.reply_text("📋 Нет подключённых групп.")
        return
    text = f"💬 *Группы ({len(chats)}):*\n\n"
    for c in chats:
        text += f"• *{c['chat_title']}* `{c['chat_id']}` _{c.get('timezone','')}_\n"
    await update.message.reply_text(text, parse_mode='Markdown')


async def send_template(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return
    try:
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment
        import io

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Расписание"
        headers = ['День', 'Название задания', 'Начало', 'Конец', 'Описание']
        hfill = PatternFill(start_color="2E1A6E", end_color="2E1A6E", fill_type="solid")
        hfont = Font(color="FFFFFF", bold=True)
        for col, h in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col, value=h)
            cell.fill = hfill
            cell.font = hfont
            cell.alignment = Alignment(horizontal='center')
        examples = [
            ['каждый', 'Башни',   '19:00', '21:30', ''],
            ['каждый', 'Башни',   '21:30', '00:00', ''],
            ['каждый', 'Стражи',  '00:00', '02:30', ''],
            ['каждый', 'Стражи',  '02:30', '05:00', ''],
            ['каждый', 'Титаны',  '05:00', '07:30', ''],
            ['каждый', 'Титаны',  '07:30', '10:00', ''],
            ['каждый', 'ПВП',     '10:00', '12:30', ''],
            ['каждый', 'ПВП',     '12:30', '15:00', ''],
            ['каждый', 'Золото',  '15:00', '19:00', ''],
        ]
        efill = PatternFill(start_color="1A1040", end_color="1A1040", fill_type="solid")
        efont = Font(color="C8C0FF")
        for ri, row in enumerate(examples, 2):
            for ci, val in enumerate(row, 1):
                cell = ws.cell(row=ri, column=ci, value=val)
                cell.fill = efill
                cell.font = efont
        ws.column_dimensions['A'].width = 10
        ws.column_dimensions['B'].width = 20
        ws.column_dimensions['C'].width = 10
        ws.column_dimensions['D'].width = 10
        ws.column_dimensions['E'].width = 25

        ws2 = wb.create_sheet("Подсказки")
        for row in [
            ["Дни: пн вт ср чт пт сб вс — или 'каждый' для всех дней"],
            ["Формат времени: ЧЧ:ММ (09:00, 22:30)"],
            ["Задания через полночь: конец < начала (22:30 → 02:00)"],
            ["Типы заданий: Башни, Стражи, Титаны, ПВП, Золото"],
            ["Или любое другое название"],
        ]:
            ws2.append(row)

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        await update.message.reply_document(
            document=buf,
            filename="kg_schedule_template.xlsx",
            caption="📊 *Шаблон расписания KG*\n\nЗаполни и пришли мне обратно — загружу автоматически.",
            parse_mode='Markdown'
        )
    except Exception as e:
        logger.error(f"Template error: {e}")
        await update.message.reply_text("❌ Не удалось создать шаблон.")


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Загружать расписание могут только администраторы.")
        return
    doc = update.message.document
    if not doc:
        return
    fname = doc.file_name or ''
    is_xlsx = fname.lower().endswith('.xlsx')
    is_csv = fname.lower().endswith('.csv')
    if not is_xlsx and not is_csv:
        await update.message.reply_text("❌ Поддерживаются `.xlsx` и `.csv`. Используй /template для шаблона.")
        return

    await update.message.reply_text("⏳ Читаю файл...")
    try:
        file = await context.bot.get_file(doc.file_id)
        file_bytes = bytes(await file.download_as_bytearray())
        tasks, errors = parse_xlsx(file_bytes) if is_xlsx else parse_csv(file_bytes)
    except ImportErr as e:
        await update.message.reply_text(f"❌ {e}")
        return
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка: {e}")
        return

    if not tasks:
        err_text = "\n".join(f"• {e}" for e in errors[:10])
        await update.message.reply_text(f"❌ Нет корректных заданий.\n\n{err_text}")
        return

    chat_id = update.effective_chat.id
    db.clear_tasks(chat_id)
    for t in tasks:
        db.add_task(chat_id, t['day_of_week'], t['name'], t['start_time'], t['end_time'], t['description'])

    by_day = {}
    for t in tasks:
        by_day.setdefault(t['day_of_week'], []).append(t)

    text = f"✅ *Расписание загружено!* ({len(tasks)} заданий)\n\n"
    for d in sorted(by_day):
        text += f"*{DAY_NAMES_SHORT[d]}:*\n"
        for t in by_day[d]:
            text += f"  • {t['name']} `{t['start_time']}–{t['end_time']}`\n"
    if errors:
        text += f"\n⚠️ Пропущено строк: {len(errors)}"
    await update.message.reply_text(text, parse_mode='Markdown')


# ─── Запуск ──────────────────────────────────────────────────────────────────

def main():
    app = Application.builder().token(BOT_TOKEN).build()

    # ConversationHandler для /setup
    setup_conv = ConversationHandler(
        entry_points=[CommandHandler('setup', setup_start)],
        states={
            OE_WEEK:       [CallbackQueryHandler(setup_week_choice, pattern='^oe_')],
            OE_TIMEZONE:   [
                CallbackQueryHandler(setup_tz_choice, pattern='^tz_'),
                MessageHandler(filters.TEXT & ~filters.COMMAND, setup_tz_text),
            ],
            OE_START_DATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, setup_start_date)],
            OE_START_TIME: [MessageHandler(filters.TEXT & ~filters.COMMAND, setup_start_time)],
            OE_ORDER_W1:   [MessageHandler(filters.TEXT & ~filters.COMMAND, setup_order_w1)],
            OE_ORDER_W24:  [MessageHandler(filters.TEXT & ~filters.COMMAND, setup_order_w24)],
            OE_CONFIRM:    [CallbackQueryHandler(setup_confirm, pattern='^oe_')],
        },
        fallbacks=[CommandHandler('cancel', setup_cancel)],
        per_chat=False,
    )

    app.add_handler(setup_conv)
    app.add_handler(CommandHandler("start",      start))
    app.add_handler(CommandHandler("schedule",   schedule_today))
    app.add_handler(CommandHandler("week",       schedule_week))
    app.add_handler(CommandHandler("setchat",    set_chat))
    app.add_handler(CommandHandler("removechat", remove_chat))
    app.add_handler(CommandHandler("listchats",  list_chats))
    app.add_handler(CommandHandler("addtask",    add_task))
    app.add_handler(CommandHandler("deltask",    delete_task))
    app.add_handler(CommandHandler("listtasks",  list_tasks))
    app.add_handler(CommandHandler("cleartasks", clear_tasks))
    app.add_handler(CommandHandler("template",   send_template))
    app.add_handler(CommandHandler("mygroup",    my_group))
    app.add_handler(CommandHandler("unlink",     unlink))
    app.add_handler(CommandHandler("chatid",     chat_id_cmd))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))

    scheduler = TaskScheduler(app.bot, db, DEFAULT_TZ)
    loop = asyncio.get_event_loop()
    loop.create_task(scheduler.run())

    logger.info("Бот запущен!")
    app.run_polling(drop_pending_updates=True)


if __name__ == '__main__':
    main()
