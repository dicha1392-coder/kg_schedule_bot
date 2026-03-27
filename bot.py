import logging
import asyncio
from datetime import datetime, date, timedelta
from typing import Optional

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
(S_TARGET_CHAT, S_MODE, S_TZ, S_DATE, S_TIME_W1, S_TIME_W24,
 S_ORDER_W1, S_ORDER_W24, S_CONFIRM) = range(9)

CB_SETUP_CHAT_PREFIX = 'setupchat|'
CB_ACTIVE_CHAT_PREFIX = 'activechat|'
CB_GUIDE_PREFIX = 'guide|'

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
        status = getattr(m, 'status', None)
        allowed = {
            "administrator",
            "creator",      # legacy Telegram status for owner
            "owner",        # safety for potential aliases
            getattr(ChatMember, "ADMINISTRATOR", "administrator"),
            getattr(ChatMember, "OWNER", "creator"),
            getattr(ChatMember, "CREATOR", "creator"),
        }
        return status in allowed
    except Exception as e:
        logger.error(f"get_chat_member: {e}")
        return False

async def is_admin(update, context):
    uid = update.effective_user.id
    if is_superadmin(uid):
        return True

    chat = update.effective_chat
    if chat.type != 'private':
        # В группе даем доступ текущим админам группы.
        if await check_admin_in_chat(context.bot, uid, chat.id):
            return True
        # Fallback: если ранее верифицирован (обратная совместимость).
        return db.is_known_group_admin(uid)

    # Личка: если уже верифицирован — ок.
    if db.is_known_group_admin(uid):
        return True

    # Авто-верификация: если пользователь админ хотя бы в одной подключенной группе.
    manageable = await _get_manageable_chats(context.bot, uid)
    if manageable:
        user = update.effective_user
        db.register_group_admin(uid, user.username or '', user.full_name or '')
        if not db.get_admin_active_chat(uid):
            db.set_admin_active_chat(uid, manageable[0]['chat_id'])
        return True

    return False

def get_chat_tz(chat_id):
    chat = db.get_chat(chat_id)
    if chat and chat.get('timezone'):
        try: return pytz.timezone(chat['timezone'])
        except: pass
    return DEFAULT_TZ

async def _get_manageable_chats(bot, user_id: int) -> list:
    chats = db.get_all_chats()
    if is_superadmin(user_id):
        return chats
    allowed = []
    for chat in chats:
        if await check_admin_in_chat(bot, user_id, chat['chat_id']):
            allowed.append(chat)
    return allowed

def _group_keyboard(chats: list, callback_prefix: str, active_chat_id: Optional[int] = None):
    kb = []
    for c in chats:
        title = c.get('chat_title') or str(c['chat_id'])
        mark = "✅ " if active_chat_id == c['chat_id'] else ""
        kb.append([InlineKeyboardButton(f"{mark}{title}", callback_data=f"{callback_prefix}{c['chat_id']}")])
    return InlineKeyboardMarkup(kb)

async def _ask_choose_active_group(update, context, prompt: str):
    user_id = update.effective_user.id
    chats = await _get_manageable_chats(context.bot, user_id)
    if not chats:
        await update.message.reply_text(
            "❌ Не вижу доступных подключённых групп.\n"
            "1) Добавь бота в группу и дай права админа\n"
            "2) Выполни /setchat в группе\n"
            "3) В личке выполни /mygroup <ID группы>"
        )
        return None
    active_chat_id = db.get_admin_active_chat(user_id)
    await update.message.reply_text(
        prompt,
        reply_markup=_group_keyboard(chats, CB_ACTIVE_CHAT_PREFIX, active_chat_id),
        parse_mode='Markdown'
    )
    return chats

async def resolve_target_chat_id(update, context, action_label: str):
    chat = update.effective_chat
    if chat.type != 'private':
        if not db.chat_is_registered(chat.id):
            title = chat.title or str(chat.id)
            db.register_chat(chat.id, title)
        return chat.id

    user_id = update.effective_user.id
    active_chat_id = db.get_admin_active_chat(user_id)
    if active_chat_id and db.chat_is_registered(active_chat_id):
        if is_superadmin(user_id) or await check_admin_in_chat(context.bot, user_id, active_chat_id):
            return active_chat_id

    chats = await _get_manageable_chats(context.bot, user_id)
    if not chats:
        await update.message.reply_text(
            "❌ Не выбрана группа для управления.\n"
            "Подключи группу через /setchat и выбери её командой /choosegroup."
        )
        return None

    if len(chats) == 1:
        only_chat_id = chats[0]['chat_id']
        db.set_admin_active_chat(user_id, only_chat_id)
        return only_chat_id

    await update.message.reply_text(
        f"🎯 Для команды *{action_label}* выбери группу.\n"
        f"После выбора повтори команду:",
        reply_markup=_group_keyboard(chats, CB_ACTIVE_CHAT_PREFIX, active_chat_id),
        parse_mode='Markdown'
    )
    return None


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
            "• /choosegroup — выбрать группу в личке\n"
            "• /mygroup — права из лички\n"
            "• /chatid — ID чата\n"
            "\n👇 Выбери раздел с подробным гайдом:"
        )
        kb = [
            [
                InlineKeyboardButton("🚀 Быстрый старт", callback_data=f"{CB_GUIDE_PREFIX}quick"),
                InlineKeyboardButton("👥 Подключить группу", callback_data=f"{CB_GUIDE_PREFIX}group"),
            ],
            [
                InlineKeyboardButton("💬 Работа из лички", callback_data=f"{CB_GUIDE_PREFIX}private"),
                InlineKeyboardButton("⚙️ Настройка ОЭ", callback_data=f"{CB_GUIDE_PREFIX}setup"),
            ],
            [
                InlineKeyboardButton("📊 Excel-шаблон", callback_data=f"{CB_GUIDE_PREFIX}excel"),
                InlineKeyboardButton("📌 Команды", callback_data=f"{CB_GUIDE_PREFIX}commands"),
            ],
        ]
        await update.message.reply_text(
            text,
            parse_mode='Markdown',
            reply_markup=InlineKeyboardMarkup(kb)
        )
        return
    await update.message.reply_text(text, parse_mode='Markdown')

async def start_guide(update, context):
    q = update.callback_query
    await q.answer()
    section = q.data.split('|', 1)[1]

    if section == 'menu':
        text = (
            "🎮 *Бот расписания Kingdom Guard*\n\n"
            "⚙️ *Меню гайдов для администратора*\n"
            "Выбери нужный раздел:"
        )
        kb = [
            [
                InlineKeyboardButton("🚀 Быстрый старт", callback_data=f"{CB_GUIDE_PREFIX}quick"),
                InlineKeyboardButton("👥 Подключить группу", callback_data=f"{CB_GUIDE_PREFIX}group"),
            ],
            [
                InlineKeyboardButton("💬 Работа из лички", callback_data=f"{CB_GUIDE_PREFIX}private"),
                InlineKeyboardButton("⚙️ Настройка ОЭ", callback_data=f"{CB_GUIDE_PREFIX}setup"),
            ],
            [
                InlineKeyboardButton("📊 Excel-шаблон", callback_data=f"{CB_GUIDE_PREFIX}excel"),
                InlineKeyboardButton("📌 Команды", callback_data=f"{CB_GUIDE_PREFIX}commands"),
            ],
        ]
        await q.edit_message_text(text, parse_mode='Markdown', reply_markup=InlineKeyboardMarkup(kb))
        return

    guides = {
        'quick': (
            "🚀 *Быстрый старт (за 2-3 минуты)*\n\n"
            "1. Добавь бота в группу и выдай права администратора.\n"
            "2. В группе выполни `/setchat`.\n"
            "3. В личке бота выполни `/mygroup <ID>` (ID возьми через `/chatid` в группе).\n"
            "4. В личке выбери группу: `/choosegroup`.\n"
            "5. Настрой расписание: `/setup` или через Excel `/template`.\n"
            "6. Проверь: `/listtasks`, для игроков — `/schedule` и `/week`."
        ),
        'group': (
            "👥 *Как подключить группу*\n\n"
            "1. Добавь бота в Telegram-группу альянса.\n"
            "2. Выдай боту права администратора (чтобы он отправлял уведомления).\n"
            "3. В группе выполни `/setchat`.\n"
            "4. При необходимости узнай ID группы: `/chatid`.\n\n"
            "После этого группа готова к настройке расписания."
        ),
        'private': (
            "💬 *Как управлять из лички*\n\n"
            "1. В личке выполни `/mygroup <ID группы>` для верификации прав.\n"
            "2. Если групп несколько — выбери активную: `/choosegroup`.\n"
            "3. Дальше команды в личке применяются к выбранной группе:\n"
            "• `/setup` — мастер настройки ОЭ\n"
            "• `/template` — получить Excel-шаблон\n"
            "• отправка `.xlsx/.csv` — импорт расписания\n"
            "• `/listtasks`, `/addtask`, `/deltask`, `/cleartasks`"
        ),
        'setup': (
            "⚙️ *Настройка ОЭ через мастер `/setup`*\n\n"
            "1. Выбери режим: Неделя 1 + Недели 2-4, или только Недели 2-4.\n"
            "2. Выбери часовой пояс альянса.\n"
            "3. Введи дату старта ОЭ.\n"
            "4. Введи время старта цикла (для недели 1 и/или 2-4).\n"
            "5. Подтверди или измени порядок заданий.\n"
            "6. Нажми «Применить» — бот сохранит расписание."
        ),
        'excel': (
            "📊 *Настройка через Excel*\n\n"
            "1. Получи шаблон командой `/template`.\n"
            "2. В файле 2 листа: `Неделя 1 (ОЭ)` и `Недели 2-4 (ОЭ)`.\n"
            "3. Заполни нужный лист (день, задание, начало, конец, описание).\n"
            "4. Сохрани файл и отправь его боту.\n"
            "5. Бот импортирует задачи в активную группу и покажет итог."
        ),
        'commands': (
            "📌 *Основные команды*\n\n"
            "*В группе:*\n"
            "• `/setchat` — подключить группу\n"
            "• `/chatid` — узнать ID группы\n"
            "• `/schedule`, `/week` — просмотр расписания\n\n"
            "*В личке (админ):*\n"
            "• `/choosegroup` — выбрать активную группу\n"
            "• `/setup` — мастер настройки\n"
            "• `/template` — Excel-шаблон\n"
            "• `/listtasks`, `/addtask`, `/deltask`, `/cleartasks`"
        ),
    }

    text = guides.get(section, "ℹ️ Раздел не найден.")
    back = [[InlineKeyboardButton("⬅️ Назад в меню", callback_data=f"{CB_GUIDE_PREFIX}menu")]]
    await q.edit_message_text(
        text,
        parse_mode='Markdown',
        reply_markup=InlineKeyboardMarkup(back)
    )


# ─── Расписание ───────────────────────────────────────────────────────────────

async def schedule_today(update, context):
    chat_id = update.effective_chat.id
    tz = get_chat_tz(chat_id)
    now = datetime.now(tz)
    now_local = now.replace(tzinfo=None)
    weekday = now_local.weekday()
    today_tasks = db.get_tasks_for_day(chat_id, weekday)
    yesterday_tasks = db.get_tasks_for_day(chat_id, (weekday - 1) % 7)

    def task_window(base_day: date, start_str: str, end_str: str):
        start_t = datetime.strptime(start_str, '%H:%M').time()
        end_t = datetime.strptime(end_str, '%H:%M').time()
        start_dt = datetime.combine(base_day, start_t)
        end_dt = datetime.combine(base_day, end_t)
        if end_dt <= start_dt:
            end_dt += timedelta(days=1)
        return start_dt, end_dt

    remaining = []
    for t in today_tasks:
        start_dt, end_dt = task_window(now_local.date(), t['start_time'], t['end_time'])
        if end_dt > now_local:
            remaining.append((start_dt, end_dt, t, False))

    yesterday_date = now_local.date() - timedelta(days=1)
    for t in yesterday_tasks:
        if t['end_time'] <= t['start_time']:
            start_dt, end_dt = task_window(yesterday_date, t['start_time'], t['end_time'])
            if end_dt > now_local:
                remaining.append((start_dt, end_dt, t, True))

    if not remaining:
        await update.message.reply_text(
            f"📅 На *{DAY_NAMES_FULL[weekday]}* оставшихся заданий нет.",
            parse_mode='Markdown'
        )
        return

    remaining.sort(key=lambda x: x[0])
    text = f"📅 *{DAY_NAMES_FULL[weekday]}: оставшиеся задания*\n\n"
    for start_dt, end_dt, t, from_yesterday in remaining:
        ov = t['end_time'] < t['start_time']
        text += f"🎯 *{t['name']}* `{t['start_time']}` — `{t['end_time']}`"
        if start_dt <= now_local < end_dt:
            text += " *идёт сейчас*"
        if from_yesterday:
            text += " *(началось вчера)*"
        elif ov:
            text += " *(→ след. день)*"
        text += "\n"
        if t['description']:
            text += f"   📝 {t['description']}\n"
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

    context.user_data.clear()
    chat = update.effective_chat

    if chat.type == 'private':
        user_id = update.effective_user.id
        chats = await _get_manageable_chats(context.bot, user_id)
        if not chats:
            await update.message.reply_text(
                "❌ Нет доступных подключённых групп.\n"
                "Сначала выполни /setchat в нужной группе, затем /mygroup <ID группы>."
            )
            return ConversationHandler.END

        if len(chats) == 1:
            target_chat_id = chats[0]['chat_id']
            db.set_admin_active_chat(user_id, target_chat_id)
            context.user_data['setup_chat_id'] = target_chat_id
            await update.message.reply_text(
                f"✅ Выбрана группа: *{chats[0].get('chat_title') or target_chat_id}*",
                parse_mode='Markdown'
            )
        else:
            active_chat_id = db.get_admin_active_chat(user_id)
            await update.message.reply_text(
                "🎯 *Выбери группу для настройки расписания:*",
                reply_markup=_group_keyboard(chats, CB_SETUP_CHAT_PREFIX, active_chat_id),
                parse_mode='Markdown'
            )
            return S_TARGET_CHAT
    else:
        target_chat_id = chat.id
        context.user_data['setup_chat_id'] = target_chat_id
        if not db.chat_is_registered(target_chat_id):
            title = chat.title or str(target_chat_id)
            db.register_chat(target_chat_id, title)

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

async def s_target_chat(update, context):
    q = update.callback_query
    await q.answer()
    user_id = q.from_user.id

    try:
        chat_id = int(q.data.split('|', 1)[1])
    except Exception:
        await q.answer("Неверный выбор группы", show_alert=True)
        return S_TARGET_CHAT

    chat = db.get_chat(chat_id)
    if not chat:
        await q.answer("Группа не найдена", show_alert=True)
        return S_TARGET_CHAT

    if not is_superadmin(user_id):
        is_group_admin = await check_admin_in_chat(context.bot, user_id, chat_id)
        if not is_group_admin:
            await q.answer("Нет прав администратора в этой группе", show_alert=True)
            return S_TARGET_CHAT

    db.set_admin_active_chat(user_id, chat_id)
    context.user_data['setup_chat_id'] = chat_id
    title = chat.get('chat_title') or str(chat_id)

    await q.edit_message_text(
        f"✅ Группа для настройки: *{title}* (`{chat_id}`)",
        parse_mode='Markdown'
    )

    kb = [
        [InlineKeyboardButton("1️⃣ Неделя 1 + Недели 2-4", callback_data='mode_full')],
        [InlineKeyboardButton("🔄 Только Недели 2-4",      callback_data='mode_w24')],
    ]
    await context.bot.send_message(
        chat_id=q.message.chat_id,
        text="⚙️ *Настройка расписания ОЭ*\n\nЧто настраиваем?",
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
    chat_info = db.get_chat(chat_id) or {}
    chat_title = chat_info.get('chat_title') or str(chat_id)
    summary = (
        f"✅ *Расписание ОЭ сохранено!*\n\n"
        f"💬 Группа: *{chat_title}*\n"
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
    db.set_admin_active_chat(user.id, chat.id)
    await update.message.reply_text(
        f"✅ Группа *{title}* подключена!\n🆔 `{chat.id}`\n\n"
        f"Теперь можешь управлять из личного чата со мной.\n"
        f"Эта группа стала активной в личке.",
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
    chat_id = await resolve_target_chat_id(update, context, "/addtask")
    if chat_id is None:
        return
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
    chat_id = await resolve_target_chat_id(update, context, "/listtasks")
    if chat_id is None:
        return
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
    chat_id = await resolve_target_chat_id(update, context, "/deltask")
    if chat_id is None:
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
    if task['chat_id'] != chat_id:
        await update.message.reply_text("❌ Это задание относится к другой группе.")
        return
    db.delete_task(task_id)
    await update.message.reply_text(f"✅ *{task['name']}* удалено.", parse_mode='Markdown')

async def clear_tasks(update, context):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return
    chat_id = await resolve_target_chat_id(update, context, "/cleartasks")
    if chat_id is None:
        return
    db.clear_tasks(chat_id)
    await update.message.reply_text("🗑️ Расписание очищено.")


# ─── Разное ───────────────────────────────────────────────────────────────────

async def chat_id_cmd(update, context):
    chat = update.effective_chat
    text = f"🆔 ID чата: `{chat.id}`"
    if chat.title:
        text = f"💬 *{chat.title}*\n" + text
    await update.message.reply_text(text, parse_mode='Markdown')

async def choose_group(update, context):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return
    if update.effective_chat.type != 'private':
        await update.message.reply_text("ℹ️ Команда /choosegroup работает в личке с ботом.")
        return
    await _ask_choose_active_group(update, context, "🎯 *Выбери активную группу для управления:*")

async def choose_group_cb(update, context):
    q = update.callback_query
    await q.answer()
    user_id = q.from_user.id

    try:
        chat_id = int(q.data.split('|', 1)[1])
    except Exception:
        await q.answer("Неверный ID группы", show_alert=True)
        return

    chat = db.get_chat(chat_id)
    if not chat:
        await q.answer("Группа не подключена", show_alert=True)
        return

    if not is_superadmin(user_id):
        is_group_admin = await check_admin_in_chat(context.bot, user_id, chat_id)
        if not is_group_admin:
            await q.answer("Нет прав администратора в этой группе", show_alert=True)
            return

    db.set_admin_active_chat(user_id, chat_id)
    title = chat.get('chat_title') or str(chat_id)
    await q.edit_message_text(
        f"✅ Активная группа установлена: *{title}* (`{chat_id}`)\n\n"
        f"Теперь команды в личке применяются к этой группе.",
        parse_mode='Markdown'
    )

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
    db.set_admin_active_chat(user_id, chat_id)
    await update.message.reply_text(
        f"✅ *Верифицирован!*\nГруппа: *{title}*\n\n"
        f"Эта группа стала активной в личке.\n"
        f"Теперь управляй: /setup /listtasks /template\n"
        f"Сменить группу: /choosegroup",
        parse_mode='Markdown'
    )

async def unlink(update, context):
    uid = update.effective_user.id
    if db.is_known_group_admin(uid):
        db.remove_group_admin(uid)
        db.clear_admin_active_chat(uid)
        await update.message.reply_text("✅ Права в личном чате отозваны.")
    else:
        await update.message.reply_text("ℹ️ Нет активных прав.")


async def send_template(update, context):
    if not await is_admin(update, context):
        await update.message.reply_text("❌ Только для администраторов.")
        return
    target_chat_id = await resolve_target_chat_id(update, context, "/template")
    if target_chat_id is None:
        return
    target_chat = db.get_chat(target_chat_id) or {}
    target_title = target_chat.get('chat_title') or str(target_chat_id)
    try:
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment
        import io

        def fill_sheet(ws, examples):
            headers = ['День', 'Название задания', 'Начало', 'Конец', 'Описание']
            hfill = PatternFill(start_color="2E1A6E", end_color="2E1A6E", fill_type="solid")
            efill = PatternFill(start_color="1A1040", end_color="1A1040", fill_type="solid")

            for col, h in enumerate(headers, 1):
                cell = ws.cell(row=1, column=col, value=h)
                cell.fill = hfill
                cell.font = Font(color="FFFFFF", bold=True)
                cell.alignment = Alignment(horizontal='center')

            for ri, row in enumerate(examples, 2):
                for ci, val in enumerate(row, 1):
                    cell = ws.cell(row=ri, column=ci, value=val)
                    cell.fill = efill
                    cell.font = Font(color="C8C0FF")

            for col, w in zip('ABCDE', [12, 22, 10, 10, 28]):
                ws.column_dimensions[col].width = w

        def make_rows(task_order):
            rows = []
            for t in calc_schedule('03:00', task_order):
                description = 'Через полночь' if t['end_time'] < t['start_time'] else ''
                rows.append(['каждый', t['name'], t['start_time'], t['end_time'], description])
            return rows

        wb = openpyxl.Workbook()
        ws_w1 = wb.active
        ws_w1.title = "Неделя 1 (ОЭ)"
        fill_sheet(ws_w1, make_rows(WEEK1_DEFAULT))

        ws_w24 = wb.create_sheet("Недели 2-4 (ОЭ)")
        fill_sheet(ws_w24, make_rows(WEEK2_4_DEFAULT))

        ws2 = wb.create_sheet("Подсказки")
        for row in [
            ["Лист 1: Неделя 1 (ОЭ), лист 2: Недели 2-4 (ОЭ)."],
            ["Редактируй нужную неделю отдельно, не смешивай их в одном листе."],
            ["При импорте бот читает активный лист файла (тот, который был открыт при сохранении)."],
            ["Дни: пн вт ср чт пт сб вс или каждый."],
            ["Золото обычно последнее и длится 4 часа (пример: 23:00 → 03:00)."],
        ]:
            ws2.append(row)
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        await update.message.reply_document(
            document=buf, filename="kg_schedule.xlsx",
            caption=(
                f"📊 *Шаблон расписания KG*\n"
                f"Группа: *{target_title}*\n\n"
                f"Есть 2 листа: Неделя 1 и Недели 2-4.\n"
                f"Заполни нужный лист и отправь файл обратно."
            ),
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
    chat_id = await resolve_target_chat_id(update, context, "импорт файла")
    if chat_id is None:
        await update.message.reply_text("ℹ️ После выбора группы отправь файл ещё раз.")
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
    db.clear_tasks(chat_id)
    for t in tasks:
        db.add_task(chat_id, t['day_of_week'], t['name'], t['start_time'], t['end_time'], t['description'])
    chat = db.get_chat(chat_id) or {}
    title = chat.get('chat_title') or str(chat_id)
    by_day = {}
    for t in tasks:
        by_day.setdefault(t['day_of_week'], []).append(t)
    text = f"✅ *Загружено {len(tasks)} заданий*\nГруппа: *{title}*\n\n"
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
            S_TARGET_CHAT:[CallbackQueryHandler(s_target_chat, pattern='^setupchat\\|')],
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
    app.add_handler(CommandHandler("choosegroup", choose_group))
    app.add_handler(CommandHandler("mygroup",    my_group))
    app.add_handler(CommandHandler("unlink",     unlink))
    app.add_handler(CommandHandler("chatid",     chat_id_cmd))
    app.add_handler(CallbackQueryHandler(start_guide, pattern='^guide\\|'))
    app.add_handler(CallbackQueryHandler(choose_group_cb, pattern='^activechat\\|'))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))

    scheduler = TaskScheduler(app.bot, db, DEFAULT_TZ)
    asyncio.get_event_loop().create_task(scheduler.run())

    logger.info("Бот запущен!")
    app.run_polling(drop_pending_updates=True)

if __name__ == '__main__':
    main()
