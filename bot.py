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
    WEEK1_DEFAULT, WEEK2_4_DEFAULT, TASK_TYPES,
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
(S_MODE, S_TZ, S_DATE, S_TIME_W1, S_TIME_W24,
 S_ORDER_W1, S_ORDER_W24, S_CONFIRM) = range(8)

TZ_CHOICES = [
    ('🇷🇺 Москва UTC+3',       'Europe/Moscow'),
    ('🇷🇺 Екатеринбург UTC+5', 'Asia/Yekaterinburg'),
    ('🇷🇺 Новосибирск UTC+7',  'Asia/Novosibirsk'),
    ('🇷🇺 Владивосток UTC+10', 'Asia/Vladivostok'),
    ('🇰🇿 Алматы UTC+5',       'Asia/Almaty'),
    ('🇺🇦 Киев UTC+2/+3',      'Europe/Kiev'),
    ('🇧🇾 Минск UTC+3',        'Europe/Minsk'),
    ('🇺🇿 Ташкент UTC+5',      'Asia/Tashkent'),
    ('🌍 Другой (ввести)',      'custom'),
]


# ─── Права ───────────────────────────────────────────────────────────────────

def is_superadmin(user_id):
    return user_id in SUPERADMIN_IDS

async def check_admin_in_chat(bot, user_id, chat_id):
    try:
        m = await bot.get_chat_member(chat_id, user_id)
        return m.status in (ChatMember.ADMINISTRATOR, ChatMember.OWNER)
    except Exception as e:
        logger.error(f"get_chat_member: {e}")
        return False

async def is_admin(update, context):
    uid = update.effective_user.id
    if is_superadmin(uid): return True
    if db.is_known_group_admin(uid): return True
    chat = update.effective_chat
    if chat.type == 'private': return False
    return await check_admin_in_chat(context.bot, uid, chat.id)

def get_chat_tz(chat_id):
    chat = db.get_chat(chat_id)
    if chat and chat.get('timezone'):
        try: return pytz.timezone(chat['timezone'])
        except: pass
    return DEFAULT_TZ


# ─── /start ──────────────────────────────────────────────────────────────────

async def start(update, context):
    admin = await is_admin(update, context)
    text = (
        "🎮 *Бот расписания Kingdom Guard*\n\n"
        "📋 *Игрокам:*\n"
        "• /schedule — расписание на сегодня\n"
        "• /week — расписание на неделю\n"
    )
    if admin:
        text += (
            "\n⚙️ *Администраторам:*\n"
            "• /setup — ⭐ настроить ОЭ\n"
            "• /setchat — подключить группу\n"
            "• /addtask — добавить задание вручную\n"
            "• /listtasks — все задания\n"
            "• /cleartasks — очистить расписание\n"
            "• /template — шаблон Excel\n"
            "• /mygroup — права из лички\n"
            "• /chatid — ID чата\n"
        )
    await update.message.reply_text(text, parse_mode='Markdown')


# ─── Расписание ───────────────────────────────────────────────────────────────

async def schedule_today(update, context):
    chat_id = update.effective_chat.id
    tz = get_chat_tz(chat_id)
    now = datetime.now(tz)
    weekday = now.weekday()
    tasks = db.get_tasks_for_day(chat_id, weekday)
    if not tasks:
        await update.message.reply_text(f"📅 На *{DAY_NAMES_FULL[weekday]}* заданий нет.", parse_mode='Markdown')
        return
    text = f"📅 *{DAY_NAMES_FULL[weekday]}:*\n\n"
    for t in tasks:
        ov = t['end_time'] < t['start_time']
        text += f"🎯 *{t['name']}* `{t['start_time']}` — `{t['end_time']}`"
        if ov: text += " *(→ след. день)*"
        text += "\n"
        if t['description']: text += f"   📝 {t['description']}\n"
    await update.message.reply_text(text, parse_mode='Markdown')

async def schedule_week(update, context):
    chat_id = update.effective_chat.id
    text = "📆 *Расписание на неделю:*\n\n"
    has_any = False
    for d, name in enumerate(DAY_NAMES_FULL):
        tasks = db.get_tasks_for_day(chat_id, d)
        if tasks:
            has_any = True
            text += f"━━━ *{name}* ━━━\n"
            for t in tasks:
                ov = t['end_time'] < t['start_time']
                text += f"• {t['name']}: `{t['start_time']}` — `{t['end_time']}`"
                if ov: text += " *(→)*"
                text += "\n"
            text += "\n"
    if not has_any:
        text = "📆 Расписание пустое. Используй /setup"
    await update.message.reply_text(text, parse_mode='Markdown')


# ─── /setup мастер ───────────────────────────────────────────────────────────

async def setup_start(update, context):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return ConversationHandler.END

    chat_id = update.effective_chat.id
    context.user_data.clear()
    context.user_data['setup_chat_id'] = chat_id

    if not db.chat_is_registered(chat_id):
        title = update.effective_chat.title or str(chat_id)
        db.register_chat(chat_id, title)

    kb = [
        [InlineKeyboardButton("1️⃣ Неделя 1 + Недели 2-4", callback_data='mode_full')],
        [InlineKeyboardButton("🔄 Только Недели 2-4",      callback_data='mode_w24')],
    ]
    await update.message.reply_text(
        "⚙️ *Настройка расписания ОЭ*\n\nЧто настраиваем?",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode='Markdown'
    )
    return S_MODE


async def s_mode(update, context):
    q = update.callback_query
    await q.answer()
    context.user_data['mode'] = q.data  # 'mode_full' or 'mode_w24'

    kb = [[InlineKeyboardButton(label, callback_data=f'tz|{val}')] for label, val in TZ_CHOICES]
    await q.edit_message_text(
        "🌍 *Часовой пояс альянса:*",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode='Markdown'
    )
    return S_TZ


async def s_tz_btn(update, context):
    q = update.callback_query
    await q.answer()
    val = q.data.split('|', 1)[1]
    if val == 'custom':
        context.user_data['awaiting_tz'] = True
        await q.edit_message_text(
            "🌍 Введи часовой пояс вручную.\n"
            "Пример: `Asia/Bangkok`, `Europe/Berlin`",
            parse_mode='Markdown'
        )
        return S_TZ
    context.user_data['tz'] = val
    context.user_data['awaiting_tz'] = False
    await q.edit_message_text(f"✅ Часовой пояс: `{val}`", parse_mode='Markdown')
    await context.bot.send_message(
        q.message.chat_id,
        "📅 *Дата начала ОЭ*\n\nВведи в формате `ДД.ММ.ГГГГ`\nНапример: `07.04.2025`",
        parse_mode='Markdown'
    )
    return S_DATE


async def s_tz_text(update, context):
    if not context.user_data.get('awaiting_tz'):
        return S_TZ
    val = update.message.text.strip()
    try:
        pytz.timezone(val)
    except Exception:
        await update.message.reply_text(f"❌ Неверный пояс: `{val}`\nПопробуй ещё раз.", parse_mode='Markdown')
        return S_TZ
    context.user_data['tz'] = val
    context.user_data['awaiting_tz'] = False
    await update.message.reply_text(
        "📅 *Дата начала ОЭ*\n\nВведи в формате `ДД.ММ.ГГГГ`\nНапример: `07.04.2025`",
        parse_mode='Markdown'
    )
    return S_DATE


async def s_date(update, context):
    text = update.message.text.strip()
    try:
        datetime.strptime(text, '%d.%m.%Y')
    except ValueError:
        await update.message.reply_text("❌ Формат: `ДД.ММ.ГГГГ`, например `07.04.2025`", parse_mode='Markdown')
        return S_DATE
    context.user_data['oe_date'] = text

    mode = context.user_data.get('mode', 'mode_full')
    if mode == 'mode_full':
        await update.message.reply_text(
            "⏰ *Время старта — Неделя 1*\n\n"
            "Введи время начала первого задания для недели 1\nФормат: `ЧЧ:ММ`",
            parse_mode='Markdown'
        )
        return S_TIME_W1
    else:
        await update.message.reply_text(
            "⏰ *Время старта — Недели 2-4*\n\n"
            "Введи время начала первого задания для недель 2-4\n"
            "Формат: `ЧЧ:ММ`\n\n"
            "💡 Если цикл 24ч начинается в 3:00 МСК — введи `03:00`",
            parse_mode='Markdown'
        )
        return S_TIME_W24


async def s_time_w1(update, context):
    text = update.message.text.strip()
    try:
        datetime.strptime(text, '%H:%M')
    except ValueError:
        await update.message.reply_text("❌ Формат: `ЧЧ:ММ`, например `08:00`", parse_mode='Markdown')
        return S_TIME_W1
    context.user_data['time_w1'] = text
    await update.message.reply_text(
        "⏰ *Время старта — Недели 2-4*\n\n"
        "Введи время начала первого задания для недель 2-4\n"
        "Формат: `ЧЧ:ММ`\n\n"
        "💡 9 заданий = 24 часа. Если цикл начинается в 3:00 МСК — введи `03:00`",
        parse_mode='Markdown'
    )
    return S_TIME_W24


async def s_time_w24(update, context):
    text = update.message.text.strip()
    try:
        datetime.strptime(text, '%H:%M')
    except ValueError:
        await update.message.reply_text("❌ Формат: `ЧЧ:ММ`, например `03:00`", parse_mode='Markdown')
        return S_TIME_W24
    context.user_data['time_w24'] = text

    mode = context.user_data.get('mode', 'mode_full')
    if mode == 'mode_full':
        await update.message.reply_text(
            "🗓️ *Порядок заданий — Неделя 1* (7 заданий)\n\n"
            f"По умолчанию: `{' '.join(WEEK1_DEFAULT)}`\n\n"
            "Напиши `ок` чтобы принять, или свой порядок:\n"
            "`Башни Титаны Башни Стражи Титаны Стражи Золото`\n\n"
            "Сокращения: Б=Башни С=Стражи Т=Титаны П=ПВП З=Золото",
            parse_mode='Markdown'
        )
        return S_ORDER_W1
    else:
        context.user_data['order_w1'] = None
        return await _ask_order_w24(update, context)


async def s_order_w1(update, context):
    text = update.message.text.strip()
    if text.lower() in ('ок', 'ok', 'да', '+'):
        context.user_data['order_w1'] = WEEK1_DEFAULT[:]
    else:
        order, err = parse_task_order(text, week=1)
        if err:
            await update.message.reply_text(f"❌ {err}", parse_mode='Markdown')
            return S_ORDER_W1
        context.user_data['order_w1'] = order
    return await _ask_order_w24(update, context)


async def _ask_order_w24(update, context):
    await update.message.reply_text(
        "🗓️ *Порядок заданий — Недели 2-4* (9 заданий)\n\n"
        f"По умолчанию: `{' '.join(WEEK2_4_DEFAULT)}`\n\n"
        "Напиши `ок` чтобы принять, или свой порядок:\n"
        "`Башни Титаны Башни Стражи ПВП Титаны Стражи ПВП Золото`\n\n"
        "Сокращения: Б=Башни С=Стражи Т=Титаны П=ПВП З=Золото",
        parse_mode='Markdown'
    )
    return S_ORDER_W24


async def s_order_w24(update, context):
    text = update.message.text.strip()
    if text.lower() in ('ок', 'ok', 'да', '+'):
        context.user_data['order_w24'] = WEEK2_4_DEFAULT[:]
    else:
        order, err = parse_task_order(text, week=2)
        if err:
            await update.message.reply_text(f"❌ {err}", parse_mode='Markdown')
            return S_ORDER_W24
        context.user_data['order_w24'] = order

    # Показываем превью
    ud = context.user_data
    time_w1  = ud.get('time_w1')
    time_w24 = ud.get('time_w24', '03:00')
    order_w1  = ud.get('order_w1')
    order_w24 = ud['order_w24']
    tz        = ud.get('tz', 'Europe/Moscow')
    oe_date   = ud.get('oe_date', '?')
    mode      = ud.get('mode', 'mode_full')

    text = f"✅ *Подтверждение настройки ОЭ*\n\n"
    text += f"🌍 Часовой пояс: `{tz}`\n"
    text += f"📅 Дата начала: `{oe_date}`\n\n"

    if order_w1 and time_w1:
        text += format_schedule_preview(time_w1, order_w1, "Неделя 1 (каждый день)") + "\n"
    text += format_schedule_preview(time_w24, order_w24, "Недели 2-4 (каждый день)")

    kb = [
        [InlineKeyboardButton("✅ Применить", callback_data='confirm_yes')],
        [InlineKeyboardButton("❌ Отмена",    callback_data='confirm_no')],
    ]
    await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode='Markdown')
    return S_CONFIRM


async def s_confirm(update, context):
    q = update.callback_query
    await q.answer()

    if q.data == 'confirm_no':
        await q.edit_message_text("❌ Настройка отменена.")
        context.user_data.clear()
        return ConversationHandler.END

    ud = context.user_data
    chat_id   = ud['setup_chat_id']
    tz        = ud.get('tz', 'Europe/Moscow')
    oe_date   = ud.get('oe_date')
    time_w1   = ud.get('time_w1')
    time_w24  = ud.get('time_w24', '03:00')
    order_w1  = ud.get('order_w1')
    order_w24 = ud['order_w24']
    mode      = ud.get('mode', 'mode_full')

    db.update_chat_timezone(chat_id, tz)
    if oe_date:
        db.update_oe_start(chat_id, oe_date)

    db.clear_tasks(chat_id)

    # Неделя 1
    if order_w1 and time_w1 and mode == 'mode_full':
        w1 = calc_schedule(time_w1, order_w1)
        for day in range(7):
            for t in w1:
                db.add_task(chat_id, day, t['name'], t['start_time'], t['end_time'])

    # Недели 2-4 — сохраняем отдельно под тегом day 7-13 (виртуальные)
    # Для простоты: если выбран только w24 — пишем на дни 0-6
    if mode == 'mode_w24':
        w24 = calc_schedule(time_w24, order_w24)
        for day in range(7):
            for t in w24:
                db.add_task(chat_id, day, t['name'], t['start_time'], t['end_time'])

    # Сохраняем w24 как "следующее расписание" в settings
    import json
    w24_data = json.dumps({'time': time_w24, 'order': order_w24})
    db.conn.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
        (f'w24_{chat_id}', w24_data)
    )
    db.conn.commit()

    count = len(db.get_all_tasks(chat_id))
    summary = (
        f"✅ *Расписание ОЭ сохранено!*\n\n"
        f"🌍 Пояс: `{tz}`\n"
        f"📅 Дата начала: `{oe_date}`\n"
        f"Записей: *{count}*\n\n"
    )
    if mode == 'mode_full':
        summary += (
            f"📌 Сейчас активно расписание *Недели 1*\n"
            f"Когда начнётся неделя 2 — запусти /setup и выбери «Только недели 2-4»"
        )
    else:
        summary += "📌 Активно расписание *Недель 2-4*"

    await q.edit_message_text(summary, parse_mode='Markdown')
    context.user_data.clear()
    return ConversationHandler.END


async def setup_cancel(update, context):
    await update.message.reply_text("❌ Настройка отменена. Начни заново: /setup")
    context.user_data.clear()
    return ConversationHandler.END


# ─── Управление группами ──────────────────────────────────────────────────────

async def set_chat(update, context):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return
    chat = update.effective_chat
    if chat.type == 'private':
        await update.message.reply_text("❌ Команду /setchat вызови в группе.", parse_mode='Markdown')
        return
    title = chat.title or str(chat.id)
    db.register_chat(chat.id, title)
    user = update.effective_user
    db.register_group_admin(user.id, user.username or '', user.full_name or '')
    await update.message.reply_text(
        f"✅ Группа *{title}* подключена!\n🆔 `{chat.id}`\n\n"
        f"Теперь можешь управлять из личного чата со мной.",
        parse_mode='Markdown'
    )

async def remove_chat(update, context):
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
    await update.message.reply_text("✅ Группа отключена.")

async def list_chats(update, context):
    if not is_superadmin(update.effective_user.id):
        await update.message.reply_text("❌ Только для создателя бота.")
        return
    chats = db.get_all_chats()
    if not chats:
        await update.message.reply_text("📋 Нет групп.")
        return
    text = f"💬 *Группы ({len(chats)}):*\n\n"
    for c in chats:
        text += f"• *{c['chat_title']}* `{c['chat_id']}` _{c.get('timezone','')}_\n"
    await update.message.reply_text(text, parse_mode='Markdown')


# ─── Ручные задания ───────────────────────────────────────────────────────────

async def add_task(update, context):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return
    chat_id = update.effective_chat.id
    args = context.args
    if len(args) < 4:
        await update.message.reply_text(
            "❌ `/addtask <день> <название> <начало> <конец> [описание]`\n"
            "Пример: `/addtask каждый Башни 03:00 05:30`",
            parse_mode='Markdown'
        )
        return
    from importer import DAY_MAP, EVERY_DAY_ALIASES
    day_arg = args[0].lower()
    name, start_str, end_str = args[1], args[2], args[3]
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
        await update.message.reply_text("❌ Формат времени: ЧЧ:ММ")
        return
    for day in days:
        db.add_task(chat_id, day, name, start_str, end_str, desc)
    ov = end_str < start_str
    added = [DAY_NAMES_SHORT[d] for d in days]
    await update.message.reply_text(
        f"✅ *{name}* добавлено! {', '.join(added)} `{start_str}`—`{end_str}`"
        + (" *(→ след. день)*" if ov else ""),
        parse_mode='Markdown'
    )

async def list_tasks(update, context):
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
        ov = t['end_time'] < t['start_time']
        text += f"[`{t['id']}`] *{t['name']}* {DAY_NAMES_SHORT[t['day_of_week']]} `{t['start_time']}–{t['end_time']}`"
        if ov: text += " *(→)*"
        text += "\n"
    text += "\nУдалить: `/deltask <ID>`"
    await update.message.reply_text(text, parse_mode='Markdown')

async def delete_task(update, context):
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
        await update.message.reply_text(f"❌ ID `{task_id}` не найден.", parse_mode='Markdown')
        return
    db.delete_task(task_id)
    await update.message.reply_text(f"✅ *{task['name']}* удалено.", parse_mode='Markdown')

async def clear_tasks(update, context):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return
    db.clear_tasks(update.effective_chat.id)
    await update.message.reply_text("🗑️ Расписание очищено.")


# ─── Разное ───────────────────────────────────────────────────────────────────

async def chat_id_cmd(update, context):
    chat = update.effective_chat
    text = f"🆔 ID чата: `{chat.id}`"
    if chat.title:
        text = f"💬 *{chat.title}*\n" + text
    await update.message.reply_text(text, parse_mode='Markdown')

async def my_group(update, context):
    user_id = update.effective_user.id
    if update.effective_chat.type != 'private':
        await update.message.reply_text("ℹ️ Используй /mygroup в личном чате: `/mygroup <ID группы>`", parse_mode='Markdown')
        return
    if not context.args:
        await update.message.reply_text("❌ `/mygroup <ID группы>`\nУзнать ID: напиши /chatid в группе.", parse_mode='Markdown')
        return
    try:
        chat_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Неверный ID.")
        return
    if not db.chat_is_registered(chat_id):
        await update.message.reply_text("❌ Группа не подключена. Напиши /setchat в группе.")
        return
    await update.message.reply_text("⏳ Проверяю права...")
    if not await check_admin_in_chat(context.bot, user_id, chat_id):
        await update.message.reply_text("❌ Ты не администратор этой группы.")
        return
    try:
        info = await context.bot.get_chat(chat_id)
        title = info.title or str(chat_id)
    except Exception:
        title = str(chat_id)
    user = update.effective_user
    db.register_group_admin(user_id, user.username or '', user.full_name or '')
    await update.message.reply_text(
        f"✅ *Верифицирован!*\nГруппа: *{title}*\n\nТеперь управляй из лички:\n/setup /listtasks /template",
        parse_mode='Markdown'
    )

async def unlink(update, context):
    uid = update.effective_user.id
    if db.is_known_group_admin(uid):
        db.remove_group_admin(uid)
        await update.message.reply_text("✅ Права в личном чате отозваны.")
    else:
        await update.message.reply_text("ℹ️ Нет активных прав.")


async def send_template(update, context):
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
        for col, h in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col, value=h)
            cell.fill = hfill
            cell.font = Font(color="FFFFFF", bold=True)
            cell.alignment = Alignment(horizontal='center')
        examples = [
            ['каждый','Башни','03:00','05:30',''],
            ['каждый','Башни','05:30','08:00',''],
            ['каждый','Стражи','08:00','10:30',''],
            ['каждый','Стражи','10:30','13:00',''],
            ['каждый','Титаны','13:00','15:30',''],
            ['каждый','Титаны','15:30','18:00',''],
            ['каждый','ПВП','18:00','20:30',''],
            ['каждый','ПВП','20:30','23:00',''],
            ['каждый','Золото','23:00','03:00','Через полночь'],
        ]
        efill = PatternFill(start_color="1A1040", end_color="1A1040", fill_type="solid")
        for ri, row in enumerate(examples, 2):
            for ci, val in enumerate(row, 1):
                cell = ws.cell(row=ri, column=ci, value=val)
                cell.fill = efill
                cell.font = Font(color="C8C0FF")
        for col, w in zip('ABCDE', [10,20,10,10,25]):
            ws.column_dimensions[col].width = w
        ws2 = wb.create_sheet("Подсказки")
        for row in [
            ["9 заданий = 24 часа (8×2.5ч + 1×4ч)"],
            ["Время старта по умолчанию: 03:00 МСК = 00:00 UTC"],
            ["Дни: пн вт ср чт пт сб вс  или  каждый"],
            ["Золото идёт последним и длится 4 часа (23:00 → 03:00)"],
        ]:
            ws2.append(row)
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        await update.message.reply_document(
            document=buf, filename="kg_schedule.xlsx",
            caption="📊 *Шаблон расписания KG*\n\nЗаполни и пришли обратно.",
            parse_mode='Markdown'
        )
    except Exception as e:
        logger.error(f"Template: {e}")
        await update.message.reply_text("❌ Ошибка создания шаблона.")


async def handle_document(update, context):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return
    doc = update.message.document
    if not doc: return
    fname = doc.file_name or ''
    is_xlsx = fname.lower().endswith('.xlsx')
    is_csv  = fname.lower().endswith('.csv')
    if not is_xlsx and not is_csv:
        await update.message.reply_text("❌ Только `.xlsx` и `.csv`")
        return
    await update.message.reply_text("⏳ Читаю файл...")
    try:
        file = await context.bot.get_file(doc.file_id)
        fb = bytes(await file.download_as_bytearray())
        tasks, errors = parse_xlsx(fb) if is_xlsx else parse_csv(fb)
    except ImportErr as e:
        await update.message.reply_text(f"❌ {e}")
        return
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка: {e}")
        return
    if not tasks:
        await update.message.reply_text("❌ Нет корректных заданий.\n" + "\n".join(f"• {e}" for e in errors[:5]))
        return
    chat_id = update.effective_chat.id
    db.clear_tasks(chat_id)
    for t in tasks:
        db.add_task(chat_id, t['day_of_week'], t['name'], t['start_time'], t['end_time'], t['description'])
    by_day = {}
    for t in tasks:
        by_day.setdefault(t['day_of_week'], []).append(t)
    text = f"✅ *Загружено {len(tasks)} заданий*\n\n"
    for d in sorted(by_day):
        text += f"*{DAY_NAMES_SHORT[d]}:* "
        text += ", ".join(f"{t['name']} `{t['start_time']}`" for t in by_day[d]) + "\n"
    if errors:
        text += f"\n⚠️ Пропущено строк: {len(errors)}"
    await update.message.reply_text(text, parse_mode='Markdown')


# ─── Запуск ──────────────────────────────────────────────────────────────────

def main():
    app = Application.builder().token(BOT_TOKEN).build()

    conv = ConversationHandler(
        entry_points=[CommandHandler('setup', setup_start)],
        states={
            S_MODE:      [CallbackQueryHandler(s_mode, pattern='^mode_')],
            S_TZ:        [
                CallbackQueryHandler(s_tz_btn, pattern='^tz\\|'),
                MessageHandler(filters.TEXT & ~filters.COMMAND, s_tz_text),
            ],
            S_DATE:      [MessageHandler(filters.TEXT & ~filters.COMMAND, s_date)],
            S_TIME_W1:   [MessageHandler(filters.TEXT & ~filters.COMMAND, s_time_w1)],
            S_TIME_W24:  [MessageHandler(filters.TEXT & ~filters.COMMAND, s_time_w24)],
            S_ORDER_W1:  [MessageHandler(filters.TEXT & ~filters.COMMAND, s_order_w1)],
            S_ORDER_W24: [MessageHandler(filters.TEXT & ~filters.COMMAND, s_order_w24)],
            S_CONFIRM:   [CallbackQueryHandler(s_confirm, pattern='^confirm_')],
        },
        fallbacks=[CommandHandler('cancel', setup_cancel)],
        per_chat=False,
    )

    app.add_handler(conv)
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
    asyncio.get_event_loop().create_task(scheduler.run())

    logger.info("Бот запущен!")
    app.run_polling(drop_pending_updates=True)

if __name__ == '__main__':
    main()
