import logging
import asyncio
import json
import os
import html
from datetime import datetime, date, timedelta
from typing import Optional

import pytz
from telegram import (
    Update, Bot, ChatMember,
    InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove,
    Chat
)
from telegram.constants import ParseMode, ChatMemberStatus
from telegram.ext import (
    Application, CommandHandler, ContextTypes,
    MessageHandler, CallbackQueryHandler, filters, ConversationHandler
)

from database import Database
from config import BOT_TOKEN, TIMEZONE, SUPERADMIN_IDS, GROQ_API_KEY, NVIDIA_API_KEY

logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

db = Database()
DEFAULT_TZ = pytz.timezone(TIMEZONE)

DAY_NAMES_SHORT = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']
DAY_NAMES_FULL  = ['Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье']

BTN_MENU = "🎮 Меню"
BTN_CHOOSE_GROUP = "🔄 Выбрать группу"
BTN_ADD_CYCLIC = "⚔️ Добавить регулярное задание"
BTN_ADD_EVENT = "🔥 Добавить разовое событие"
BTN_SETUP_OE = "🛡 Настроить ОЭ"
BTN_MANAGE_OE = "⚙️ Управление ОЭ"
BTN_PLAN = "📅 План на день"
BTN_TASKS = "📋 Задания"
BTN_SCHEDULE = "📊 Расписание"
BTN_QUICK = "⚡ Быстрая задача"
BTN_INSTRUCTION = "📖 Инструкция"

REPLY_KB_TEXT_SET = {
    BTN_MENU, BTN_CHOOSE_GROUP, BTN_ADD_CYCLIC, BTN_ADD_EVENT, BTN_SETUP_OE,
    BTN_MANAGE_OE, BTN_PLAN, BTN_TASKS, BTN_SCHEDULE, BTN_QUICK, BTN_INSTRUCTION
}

# Состояния для разовых событий
(EV_GROUP, EV_NAME, EV_DATE, EV_TIME, EV_ADMIN_NOTIFY, EV_PLAYER_NOTIFY, EV_PLAYER_NOTIFY_CUSTOM, EV_CONFIRM) = range(10, 18)

# Состояния для цикличных событий
(CYC_GROUP, CYC_DAY, CYC_NAME, CYC_START, CYC_END, CYC_ADMIN_NOTIFY, CYC_PLAYER_NOTIFY, CYC_PLAYER_NOTIFY_CUSTOM, CYC_CONFIRM) = range(20, 29)


def _reset_ai_state(context):
    """Сбрасывает AI-режим (вне быстрой задачи не должно триггерить AI)."""
    context.user_data['ai_quick_mode'] = False
    context.user_data.pop('ai_wizard', None)


def _wizard_enter(context, name: str):
    """Отмечает активный wizard, блокирует AI-обработку параллельно."""
    context.user_data['active_wizard'] = name
    _reset_ai_state(context)


def _wizard_exit(context):
    context.user_data.pop('active_wizard', None)


def _parse_minutes_csv(raw: str):
    """
    Разбирает строку вида 'N,M,K' в список неотрицательных int (минуты).
    0 = в момент старта. Максимум 1440 (24 часа). Возвращает отсортированный
    по убыванию список без дубликатов, или None при ошибке.
    """
    if not raw:
        return None
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not parts:
        return None
    result = []
    for p in parts:
        try:
            n = int(p)
        except ValueError:
            return None
        if n < 0 or n > 1440:
            return None
        result.append(n)
    return sorted(set(result), reverse=True)

# ─── Права и Утилиты ──────────────────────────────────────────────────────────

def is_superadmin(user_id):
    return user_id in SUPERADMIN_IDS

async def check_admin_in_chat(bot, user_id, chat_id):
    try:
        m = await bot.get_chat_member(chat_id, user_id)
        return m.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except Exception as e:
        return False

async def is_admin(update, context):
    uid = update.effective_user.id
    if is_superadmin(uid): return True
    chat = update.effective_chat
    if chat.type in (Chat.GROUP, Chat.SUPERGROUP):
        if await check_admin_in_chat(context.bot, uid, chat.id): return True
        return db.is_known_group_admin(uid)
    if db.is_known_group_admin(uid): return True
    chats = await _get_manageable_chats(context.bot, uid)
    if chats:
        user = update.effective_user
        db.register_group_admin(uid, user.username or '', user.full_name or '')
        if not db.get_admin_active_chat(uid):
            db.set_admin_active_chat(uid, chats[0]['chat_id'])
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
    if is_superadmin(user_id): return list(chats)
    allowed = []
    for chat in chats:
        if await check_admin_in_chat(bot, user_id, chat['chat_id']):
            allowed.append(chat)
    return allowed

def escape_md(text: str) -> str:
    import re
    special = r'\_*[]()~`>#+-=|{}.!'
    return re.sub(r'([' + re.escape(special) + r'])', r'\\\1', str(text))

def escape_html(text: str) -> str:
    return html.escape(str(text), quote=False)

# ─── Постоянная клавиатура (ReplyKeyboard) ────────────────────────────────────

ADMIN_REPLY_KB = ReplyKeyboardMarkup(
    [
        [KeyboardButton(BTN_MENU), KeyboardButton(BTN_CHOOSE_GROUP)],
        [KeyboardButton(BTN_ADD_EVENT), KeyboardButton(BTN_SETUP_OE)],
        [KeyboardButton(BTN_MANAGE_OE), KeyboardButton(BTN_TASKS)],
        [KeyboardButton(BTN_PLAN), KeyboardButton(BTN_SCHEDULE)],
        [KeyboardButton(BTN_QUICK), KeyboardButton(BTN_INSTRUCTION)],
    ],
    resize_keyboard=True,
    is_persistent=True,       # остаётся открытой всегда
    input_field_placeholder="Напишите задачу или выберите действие…"
)

# ─── Главное меню ─────────────────────────────────────────────────────────────

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type in (Chat.GROUP, Chat.SUPERGROUP):
        await update.message.reply_text(
            "🎮 <b>Бот расписания Kingdom Guard активен!</b>\n\n"
            "Я напомню админам про ОЭ, регулярные задания и разовые события, "
            "а игрокам буду публиковать анонсы и план на день.\n\n"
            "<b>Команды для всех:</b>\n"
            "📅 /schedule — расписание на сегодня\n"
            "📆 /week — расписание на неделю\n\n"
            "<b>Команды для админов (в этой группе):</b>\n"
            "🔗 /setchat — привязать группу к боту\n"
            "🧵 /set_oe_topic — топик для ОЭ/регулярок (в нужной теме)\n"
            "🧵 /set_event_topic — топик для разовых событий\n\n"
            "Дальше админ открывает <b>личку с ботом</b> и управляет расписанием оттуда.",
            parse_mode=ParseMode.HTML
        )
        return

    admin = await is_admin(update, context)
    if admin:
        # Если юзер вернулся после блокировки — сбрасываем флаг,
        # чтобы при следующей блокировке суперу снова пришло уведомление.
        try:
            db.set_admin_block_notified(update.effective_user.id, False)
        except Exception:
            pass
        await send_admin_menu(update, context)
    else:
        await update.message.reply_text(
            "👋 <b>Привет! Я бот расписания Kingdom Guard.</b>\n\n"
            "Я помогаю альянсу не пропустить Огненную Экспедицию, регулярные задания, "
            "разовые события и публикую план на день.\n\n"
            "🚀 <b>Как подключить меня к вашему альянсу:</b>\n"
            "1️⃣ Добавьте меня в группу альянса\n"
            "2️⃣ Выдайте права <b>Администратора</b> (см. список ниже)\n"
            "3️⃣ В группе напишите: <code>/setchat</code>\n"
            "4️⃣ Вернитесь сюда в личку и нажмите <code>/start</code> ещё раз — "
            "откроется меню администратора.\n\n"
            "🛡 <b>Права админа, которые нужны боту:</b>\n"
            "✅ Изменение профиля группы\n"
            "✅ Управление темами <i>(если в группе есть темы/forum)</i>\n"
            "✅ Закрепление сообщений <i>(чтобы закреплять расписание)</i>\n"
            "⬜️ Остальные права можно не выдавать.\n\n"
            "❓ Подробная инструкция со скриншотами — в меню «📖 Инструкция» после привязки группы.",
            parse_mode=ParseMode.HTML
        )

async def handle_reply_kb_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обрабатывает нажатия кнопок постоянной клавиатуры."""
    if update.effective_chat.type != Chat.PRIVATE:
        return
    if not await is_admin(update, context):
        return
    text = update.message.text

    # Любая кнопка кроме «⚡ Быстрая задача» снимает AI-режим.
    if text != BTN_QUICK:
        _reset_ai_state(context)

    if text == BTN_MENU:
        await send_admin_menu(update, context)
    elif text == BTN_CHOOSE_GROUP:
        await _show_choose_group_menu(update, context)
    elif text == BTN_PLAN:
        context.user_data['plan_state'] = None
        await _show_daily_plan_menu(update, context)
    elif text == BTN_TASKS:
        await _show_list_tasks(update, context)
    elif text == BTN_SCHEDULE:
        await cmd_schedule(update, context)
    elif text == BTN_MANAGE_OE:
        await _show_oe_manage(update, context)
    elif text == BTN_INSTRUCTION:
        await _show_instruction(update, context)
    elif text == BTN_QUICK:
        context.user_data['ai_quick_mode'] = True
        if not (NVIDIA_API_KEY or GROQ_API_KEY):
            await update.message.reply_text(
                "⚠️ AI не настроен. Добавьте ключи, чтобы использовать быстрые задачи.",
                parse_mode=ParseMode.HTML
            )
            return
        await update.message.reply_text(
            "⚡ <b>Быстрая задача</b>\n\n"
            "Напишите или надиктуйте задачу. Я сначала покажу черновик, "
            "и сохраню только после вашего подтверждения:\n\n"
            '• <i>"Поставь Башни завтра в 15:00"</i>\n'
            '• <i>"Добавь Золото каждую среду с 20:00 до 22:30"</i>\n'
            '• <i>"План: 1. Титаны 2. Стражи 3. Башни"</i>',
            parse_mode=ParseMode.HTML
        )
    elif text in (BTN_ADD_EVENT, BTN_ADD_CYCLIC, BTN_SETUP_OE):
        # Эти кнопки запускают ConversationHandler через отдельные entry_points.
        return


async def _show_choose_group_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chats = await _get_manageable_chats(context.bot, user_id)
    if not chats:
        text = "⚠️ Не найдено групп, где у вас есть права администратора."
        if update.callback_query:
            await update.callback_query.edit_message_text(text)
        else:
            await update.message.reply_text(text)
        return

    kb = [[InlineKeyboardButton(f"📌 {c['chat_title']}", callback_data=f"setgroup|{c['chat_id']}")] for c in chats]
    kb.append([InlineKeyboardButton("🔙 Назад", callback_data="menu|back")])
    text = "📌 <b>Выберите группу:</b>"
    markup = InlineKeyboardMarkup(kb)
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    else:
        await update.message.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)


async def cmd_notify_on(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != Chat.PRIVATE:
        return
    uid = update.effective_user.id
    user = update.effective_user
    # Регистрируем на случай если админа ещё нет в таблице
    if not db.is_known_group_admin(uid):
        chats = await _get_manageable_chats(context.bot, uid)
        if not chats and not is_superadmin(uid):
            await update.message.reply_text(
                "⚠️ Вы не администратор ни одной подключённой группы. "
                "Сначала добавьте бота в группу и выполните /setchat.",
                parse_mode=ParseMode.HTML,
            )
            return
        db.register_group_admin(uid, user.username or '', user.full_name or '')
    db.set_admin_notify(uid, True)
    try:
        db.set_admin_block_notified(uid, False)
    except Exception:
        pass
    await update.message.reply_text(
        "🔔 Уведомления включены. Буду присылать вам задания в ЛС.",
        parse_mode=ParseMode.HTML,
    )


async def cmd_notify_off(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != Chat.PRIVATE:
        return
    uid = update.effective_user.id
    db.set_admin_notify(uid, False)
    await update.message.reply_text(
        "🔕 Уведомления выключены. Не буду больше присылать задания в ЛС.\n"
        "Снова включить: /notify_on",
        parse_mode=ParseMode.HTML,
    )


async def send_admin_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    active_chat_id = db.get_admin_active_chat(uid)
    active_label = "Не выбрана"
    if active_chat_id:
        c = db.get_chat(active_chat_id)
        if c: active_label = c['chat_title']

    ai_badge = " 🤖" if (NVIDIA_API_KEY or GROQ_API_KEY) else ""
    notify_on = db.get_admin_notify(uid)
    notify_label = "🔔 Уведомления: ВКЛ" if notify_on else "🔕 Уведомления: ВЫКЛ"
    kb = [
        [InlineKeyboardButton("🔄 Выбрать группу", callback_data="menu|choose_group")],
        [InlineKeyboardButton("🛡 Настроить ОЭ (21 день)", callback_data="start_oe_setup")],
        [InlineKeyboardButton("⚙️ Управление ОЭ (редактор/пауза)", callback_data="menu|oe_manage")],
        [InlineKeyboardButton("🔥 Добавить разовое событие", callback_data="start_add_event")],
        [InlineKeyboardButton(f"📅 План на день{ai_badge}", callback_data="menu|daily_plan")],
        [InlineKeyboardButton("📋 Список всех заданий", callback_data="menu|list_tasks")],
        [InlineKeyboardButton(notify_label, callback_data="menu|notify_toggle")],
        [InlineKeyboardButton("📖 Инструкция по настройке", callback_data="menu|instruction")],
    ]
    notify_hint = (
        "🔔 Уведомления о заданиях: <b>включены</b> (получаете в ЛС)."
        if notify_on else
        "🔕 Уведомления о заданиях: <b>выключены</b>. Нажмите кнопку ниже, если хотите их получать."
    )
    text = (
        f"🎮 <b>Главное меню администратора</b>\n\n"
        f"📌 Текущая группа: <b>{active_label}</b>\n"
        f"{notify_hint}\n\n"
        f"Выберите действие:"
    )
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    else:
        # При первом входе отправляем инлайн-меню И перманентную клавиатуру (кубик)
        await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        await update.message.reply_text("📍 Постоянное меню открыто внизу экрана.", reply_markup=ADMIN_REPLY_KB)

async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    action = q.data.split("|")[1]

    if action == "back":
        await send_admin_menu(update, context)
    elif action == "choose_group":
        await _show_choose_group_menu(update, context)
    elif action == "list_tasks":
        await _show_list_tasks(update, context)
    elif action == "oe_manage":
        await _show_oe_manage(update, context)
    elif action == "daily_plan":
        await _show_daily_plan_menu(update, context)
    elif action == "instruction":
        await _show_instruction(update, context)
    elif action == "notify_toggle":
        uid = update.effective_user.id
        cur = db.get_admin_notify(uid)
        db.set_admin_notify(uid, not cur)
        if not cur:
            # включили — сбросим флаг «супер уже в курсе что блокнут»
            try:
                db.set_admin_block_notified(uid, False)
            except Exception:
                pass
        new_state = "ВКЛ" if not cur else "ВЫКЛ"
        try:
            await q.answer(f"Уведомления: {new_state}", show_alert=False)
        except Exception:
            pass
        await send_admin_menu(update, context)

async def _show_instruction(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    text = (
        "📖 <b>Инструкция по настройке бота</b>\n\n"
        "Если вы только что добавили бота — пройдите шаги 1→2→3 по порядку.\n"
        "Остальные разделы можно читать по мере надобности."
    )
    kb = [
        [InlineKeyboardButton("1) Подключить бота к группе", callback_data="instr|connect")],
        [InlineKeyboardButton("2) Права администратора", callback_data="instr|rights")],
        [InlineKeyboardButton("3) Выбрать группу в личке", callback_data="instr|choose_group")],
        [InlineKeyboardButton("Топики / Темы (Forums)", callback_data="instr|topics")],
        [InlineKeyboardButton("ОЭ (настройка/редактор/пауза)", callback_data="instr|oe")],
        [InlineKeyboardButton("Разовые события", callback_data="instr|event")],
        [InlineKeyboardButton("План на день", callback_data="instr|plan")],
        [InlineKeyboardButton("Быстрые AI-команды", callback_data="instr|ai")],
        [InlineKeyboardButton("Не приходят уведомления (частые причины)", callback_data="instr|notify_issues")],
        [InlineKeyboardButton("🔙 Назад", callback_data="menu|back")],
    ]
    markup = InlineKeyboardMarkup(kb)
    if q:
        await q.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    else:
        await update.message.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)


async def instruction_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    section = (q.data or "").split("|", 1)[1] if "|" in (q.data or "") else ""

    sections = {
        "connect": (
            "1) <b>Подключить бота к группе</b>\n\n"
            "<b>Шаг 1.</b> Откройте группу альянса → «Участники» → «Добавить участника» → найдите бота по @username и добавьте.\n\n"
            "<b>Шаг 2.</b> Откройте профиль бота в списке участников → «Повысить до администратора» и выдайте права "
            "(список — см. раздел «2) Права администратора»).\n\n"
            "<b>Шаг 3.</b> В самой группе отправьте команду:\n"
            "<code>/setchat</code>\n"
            "Бот ответит, что группа подключена.\n\n"
            "<b>Шаг 4.</b> Каждый админ должен открыть <b>личку бота</b> и нажать <code>/start</code>. "
            "Без этого Telegram не даёт боту писать админу первым, и напоминания не будут доходить.\n\n"
            "<b>Шаг 5.</b> В личке нажмите «🔄 Выбрать группу» и выберите только что подключённую группу."
        ),
        "rights": (
            "2) <b>Права администратора</b>\n\n"
            "В Telegram откройте: <b>Группа → Управление → Администраторы → [имя бота] → Права</b>.\n\n"
            "<b>✅ Обязательно включите:</b>\n"
            "• <b>Изменение профиля группы</b> — для служебных операций\n"
            "• <b>Закрепление сообщений</b> — чтобы бот мог закреплять расписание и план на день\n"
            "• <b>Управление темами</b> — если в группе включены темы/Forum, бот должен уметь писать в нужные топики\n\n"
            "<b>⬜️ Остальные можно оставить выключенными:</b>\n"
            "• Удаление сообщений\n"
            "• Блокировка пользователей\n"
            "• Добавление участников\n"
            "• Управление видеочатами\n"
            "• Управление историями\n"
            "• Изменение тегов участников\n"
            "• Анонимность\n"
            "• Добавление администраторов\n\n"
            "💡 Если после выдачи прав бот всё равно не пишет в группу — снимите и снова выдайте права, "
            "затем в группе ещё раз отправьте <code>/setchat</code>."
        ),
        "choose_group": (
            "3) <b>Выбрать группу в личке</b>\n\n"
            "Один админ может обслуживать несколько групп. В личке:\n"
            "1. Нажмите <b>«🔄 Выбрать группу»</b>\n"
            "2. Выберите нужный чат\n\n"
            "После этого все задачи, которые вы создаёте в личке, будут относиться к выбранной группе."
        ),
        "topics": (
            "<b>Топики / Темы (Forums)</b>\n\n"
            "Если группа с темами:\n"
            "- Зайдите в тему для ОЭ/регулярных → напишите <code>/set_oe_topic</code>\n"
            "- Зайдите в тему для разовых событий → напишите <code>/set_event_topic</code>\n\n"
            "Так бот будет публиковать разные уведомления в разные темы."
        ),
        "event": (
            "<b>Разовые события</b>\n\n"
            "В личке:\n"
            "1. Нажмите <b>«🔥 Добавить разовое событие»</b>\n"
            "2. Укажите название\n"
            "3. Укажите дату/время\n"
            "4. Выберите, за сколько минут напоминать админам\n"
            "5. Выберите, когда анонсировать игрокам\n\n"
            "Если событие отменилось — откройте <b>«📋 Задания»</b> и удалите его."
        ),
        "oe": (
            "<b>Огненная Экспедиция (ОЭ) — основа расписания</b>\n\n"
            "ОЭ = еженедельные задания альянса на 21 день. Это и есть «регулярные задания».\n\n"
            "<b>Первая настройка (в личке):</b>\n"
            "1. Нажмите «🛡 Настроить ОЭ»\n"
            "2. Введите дату старта (понедельник)\n"
            "3. Часовой пояс (или «ок» — оставить текущий)\n"
            "4. Время начала и последовательность для <b>первых 6 дней</b>\n"
            "5. Время начала и последовательность для <b>остальных 15 дней</b>\n\n"
            "<b>Редактирование (меню «⚙️ Управление ОЭ»):</b>\n"
            "• «✏️ Шаблон первых 6 дней» — поменять время/набор заданий для дней 1–6\n"
            "• «✏️ Шаблон дней 7–21» — поменять для недель 2–3\n"
            "• «📅 Выбрать день» — точечно править задания конкретного дня (время, уведомления, статус)\n"
            "• «📋 Все задания (21 день)» — полный список с редактором\n"
            "• «⏸ Пауза» / «▶️ Возобновить» — военное положение с пересчётом"
        ),
        "plan": (
            "<b>План на день</b>\n\n"
            "В личке:\n"
            "1. Нажмите <b>«📅 План на день»</b>\n"
            "2. Напишите текст плана (или надиктуйте голосом)\n"
            "3. Выберите: отправить сейчас или запланировать\n\n"
            "Если ошиблись — в этом же меню можно удалить или отредактировать план."
        ),
        "ai": (
            "<b>Быстрые AI-команды</b>\n\n"
            "Нажмите <b>«⚡ Быстрая задача»</b> и напишите/надиктуйте команду.\n"
            "Бот сначала покажет <b>черновик</b>, а сохранит только после подтверждения.\n\n"
            "Примеры:\n"
            "<code>Поставь Башни завтра в 15:00</code>\n"
            "<code>Добавь Золото каждую среду с 20:00 до 22:30</code>\n"
            "<code>План на день: Титаны, Стражи, Башни</code>"
        ),
        "notify_issues": (
            "<b>Не приходят уведомления</b> (частые причины)\n\n"
            "1) Админ не запускал личку бота\n"
            "- Каждый админ должен нажать <code>/start</code> в личке, иначе бот не может писать первым.\n\n"
            "2) Не выбрана активная группа в личке\n"
            "- Нажмите <b>«🔄 Выбрать группу»</b> и выберите чат.\n\n"
            "3) Бот не админ/нет прав\n"
            "- В группе у бота должны быть права администратора, включая возможность писать сообщения.\n\n"
            "4) Топики\n"
            "- Если используете темы, проверьте что <code>/set_oe_topic</code> и <code>/set_event_topic</code> установлены в нужных темах."
        ),
    }

    text = sections.get(section, "Раздел не найден.")
    kb = [
        [InlineKeyboardButton("⬅️ В инструкцию", callback_data="menu|instruction")],
        [InlineKeyboardButton("🏠 В меню", callback_data="menu|back")],
    ]
    await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)

async def setgroup_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    chat_id = int(q.data.split("|")[1])
    db.set_admin_active_chat(q.from_user.id, chat_id)
    await send_admin_menu(update, context)

# ─── Ручные подтверждения админами ───────────────────────────────────────────

async def admin_confirm_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    parts = q.data.split("|")
    action = parts[0]
    conf_id = int(parts[1])

    conf = db.get_confirmation(conf_id)
    if not conf:
        await q.edit_message_text("❌ Задание уже удалено или не актуально.")
        return

    chat_id = conf['chat_id']
    chat = db.get_chat(chat_id)
    title = chat['chat_title'] if chat else "Группа"

    # Имя текущего администратора
    admin_user = q.from_user
    admin_name = admin_user.full_name or admin_user.username or f"ID:{admin_user.id}"
    admin_mention = f"<a href='tg://user?id={admin_user.id}'>{admin_name}</a>"

    # Детали задания
    task_name = "Неизвестное задание"
    task_type = conf['task_type']
    if task_type == 'cyclic':
        t = db.get_cyclic_task_by_id(conf['task_id'])
        if t: task_name = t['name']
    elif task_type == 'event':
        t = db.get_event_task_by_id(conf['task_id'])
        if t: task_name = t['name']
    elif task_type == 'oe':
        t = db.get_oe_task_by_id(conf['task_id'])
        if t: task_name = t['name']

    if action == "admin_take":
        if conf['status'] != 'pending_take':
            # Показываем кто уже взял
            taken_name = conf.get('taken_by_name') or "Другой администратор"
            await q.edit_message_text(
                f"⚠️ Задание уже взял в работу: <b>{taken_name}</b>",
                parse_mode=ParseMode.HTML
            )
            return

        db.update_confirmation_status(conf_id, 'taken', admin_user.id, admin_name)

        # Уведомляем других администраторов что кто-то взял задание
        admins = db.get_all_group_admins()
        for adm in admins:
            if adm['user_id'] != admin_user.id and db.get_admin_active_chat(adm['user_id']) == chat_id:
                try:
                    await context.bot.send_message(
                        chat_id=adm['user_id'],
                        text=f"👤 {admin_mention} взял(а) в работу задание <b>{task_name}</b>.",
                        parse_mode=ParseMode.HTML
                    )
                except Exception:
                    pass

        kb = [[InlineKeyboardButton("✅ Я поставил(а) задание", callback_data=f"admin_done|{conf_id}")]]
        await q.edit_message_text(
            f"✋ Вы взяли задание в работу:\n"
            f"⚔️ <b>{task_name}</b>\n"
            f"📌 Группа: {title}\n\n"
            f"Зайдите в игру и поставьте задание. Затем нажмите кнопку ниже.",
            reply_markup=InlineKeyboardMarkup(kb),
            parse_mode=ParseMode.HTML
        )

    elif action == "admin_done":
        if conf['status'] == 'completed':
            done_name = conf.get('done_by_name') or "Администратор"
            await q.edit_message_text(
                f"✅ Задание уже подтверждено администратором <b>{done_name}</b>.",
                parse_mode=ParseMode.HTML
            )
            return

        db.update_confirmation_status(conf_id, 'completed', admin_user.id, admin_name)

        if task_type == 'oe':
            db.update_oe_task_status(conf['task_id'], 'active')

        # Определяем нужный топик
        thread_id = None
        if chat:
            thread_id = chat.get('cyclic_thread_id') if task_type in ('cyclic', 'oe') else chat.get('event_thread_id')

        # Публичное уведомление в группу — с именем администратора
        group_msg_id = None
        try:
            sent = await context.bot.send_message(
                chat_id=chat_id,
                text=(
                    f"🎮 <b>ЗАДАНИЕ НАЧАЛОСЬ!</b>\n\n"
                    f"⚔️ <b>{task_name}</b>\n\n"
                    f"✅ Поставил(а): {admin_mention}"
                ),
                parse_mode=ParseMode.HTML,
                message_thread_id=thread_id
            )
            group_msg_id = sent.message_id
            try:
                db.update_confirmation_group_msg(conf_id, group_msg_id)
            except Exception as e:
                logger.warning(f"update_confirmation_group_msg failed: {e}")
        except Exception as e:
            logger.error(f"Не удалось отправить сообщение в группу {chat_id}: {e}")
            await q.message.reply_text(
                f"⚠️ Задание отмечено, но уведомление в группу не отправлено.\n"
                f"Ошибка: {e}\n\n"
                f"Убедитесь что бот — администратор группы!"
            )

        # DM админу: подтверждение + кнопка отката
        undo_kb = [[InlineKeyboardButton("↩️ Отменить (нажал случайно)", callback_data=f"admin_undo|{conf_id}")]]
        await q.edit_message_text(
            f"✅ Отлично, <b>{admin_name}</b>! Вы подтвердили старт задания <b>{task_name}</b>.\n\n"
            f"Если нажали случайно — можно откатить кнопкой ниже.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(undo_kb),
        )

    elif action == "admin_undo":
        # Откат случайного подтверждения «Я поставил»
        if conf['status'] != 'completed':
            await q.edit_message_text("⚠️ Откатывать нечего — подтверждение не в статусе «завершено».")
            return
        # Возвращаем задание в pending
        if task_type == 'oe':
            try:
                db.update_oe_task_status(conf['task_id'], 'pending')
            except Exception as e:
                logger.warning(f"undo: reset oe status failed: {e}")
        # Удаляем публикацию из группы
        gm_id = conf.get('group_msg_id')
        if gm_id:
            try:
                await context.bot.delete_message(chat_id=chat_id, message_id=gm_id)
            except Exception as e:
                logger.warning(f"undo: delete group msg failed: {e}")
        # Сбрасываем confirmation обратно в pending_take — чтобы другой админ мог взять
        try:
            db.update_confirmation_status(conf_id, 'pending_take')
        except Exception as e:
            logger.warning(f"undo: reset conf status failed: {e}")
        retry_kb = [[InlineKeyboardButton("✅ Я принял(а), готов ставить", callback_data=f"admin_take|{conf_id}")]]
        await q.edit_message_text(
            f"↩️ Откат выполнен. Задание <b>{task_name}</b> снова в статусе «не поставлено».\n"
            f"Публикация в группе удалена. Если хотите попробовать ещё раз — нажмите кнопку ниже.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(retry_kb),
        )

    elif action == "admin_finish_event":
        task_id = conf['task_id']
        t = db.get_event_task_by_id(task_id)
        if t:
            db.delete_event_task(task_id, actor_user_id=admin_user.id, actor_name=admin_name)
            await q.edit_message_text(
                f"✅ Разовое событие <b>{t['name']}</b> завершено и удалено из расписания.",
                parse_mode=ParseMode.HTML
            )
        else:
            await q.edit_message_text("❌ Событие уже было удалено.")


# ─── Расписание (Просмотр) ────────────────────────────────────────────────────

async def _show_list_tasks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Менеджер заданий (админский). Входная точка: показывает выбор типа.
    Дальше всё работает через callback `taskmng|...`.
    """
    chat_id = db.get_admin_active_chat(update.effective_user.id)
    if not chat_id:
        msg = "⚠️ Сначала выберите группу в меню: «🔄 Выбрать группу»."
        if update.callback_query:
            await update.callback_query.edit_message_text(msg)
        else:
            await update.message.reply_text(msg)
        return
    await _taskmng_show_home(update, context)


TASKMNG_PAGE_SIZE = 10


async def _taskmng_show_home(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    user_id = update.effective_user.id
    chat_id = db.get_admin_active_chat(user_id)
    if not chat_id:
        await send_admin_menu(update, context)
        return

    event_count = len(db.get_all_event_tasks(chat_id))
    todo_count = len(db.get_upcoming_todos(chat_id))

    tz = get_chat_tz(chat_id)
    today_str = datetime.now(tz).strftime("%d.%m.%Y")
    oe_today_count = len(db.get_oe_tasks_for_date(chat_id, today_str))
    oe_all_count = len(db.get_all_oe_tasks(chat_id))

    text = (
        "📋 <b>Менеджер заданий</b>\n\n"
        "Выберите раздел:\n\n"
        f"🛡 ОЭ сегодня: <b>{oe_today_count}</b>\n"
        f"🛡 ОЭ всего (21 день): <b>{oe_all_count}</b>\n"
        f"🔥 Разовые события: <b>{event_count}</b>\n"
        f"📅 Планы на день: <b>{todo_count}</b>\n"
    )

    kb = [
        [InlineKeyboardButton("🛡 ОЭ сегодня", callback_data="taskmng|list|oe_today|0")],
        [InlineKeyboardButton("🛡 ОЭ — все 21 день", callback_data="taskmng|list|oe_all|0")],
        [InlineKeyboardButton("🔥 Разовые события", callback_data="taskmng|list|event|0")],
        [InlineKeyboardButton("📅 Планы на день", callback_data="taskmng|list|todo|0")],
        [InlineKeyboardButton("🔙 Назад", callback_data="menu|back")],
    ]
    markup = InlineKeyboardMarkup(kb)
    if q:
        await q.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    else:
        await update.message.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)


def _taskmng_format_item(task_type: str, item: dict) -> str:
    if task_type == "cyclic":
        day = item.get("day_of_week", 0)
        day_name = DAY_NAMES_SHORT[day] if 0 <= day <= 6 else str(day)
        return f"🔄 <b>{escape_html(day_name)}</b> <code>{escape_html(item['start_time'])}-{escape_html(item['end_time'])}</code> — {escape_html(item['name'])}"
    if task_type == "event":
        return f"🔥 <b>{escape_html(item['event_date'])}</b> <code>{escape_html(item['event_time'])}</code> — {escape_html(item['name'])}"
    if task_type == "todo":
        return f"📅 <b>{escape_html(item['date'])}</b> <code>{escape_html(item['publish_time'])}</code>\n{escape_html(item['content'][:120])}"
    if task_type == "oe_today":
        status_ico = "✅" if item.get("status") == "completed" else "▶️"
        return f"{status_ico} <code>{escape_html(item['start_time'])}</code> — {escape_html(item['name'])}"
    if task_type == "oe_all":
        status_ico = "✅" if item.get("status") == "completed" else ("⏭" if item.get("status") == "skipped" else "▶️")
        day_num = item.get("day_num", "")
        return f"{status_ico} День {day_num} • <b>{escape_html(item.get('task_date',''))}</b> <code>{escape_html(item['start_time'])}-{escape_html(item.get('end_time',''))}</code> — {escape_html(item['name'])}"
    return escape_html(str(item))


async def task_manager_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    parts = (q.data or "").split("|")
    # taskmng|action|...
    action = parts[1] if len(parts) > 1 else ""
    user_id = q.from_user.id
    chat_id = db.get_admin_active_chat(user_id)
    if not chat_id:
        await send_admin_menu(update, context)
        return

    if action == "home":
        await _taskmng_show_home(update, context)
        return

    if action == "list":
        task_type = parts[2] if len(parts) > 2 else "cyclic"
        try:
            page = int(parts[3]) if len(parts) > 3 else 0
        except ValueError:
            page = 0
        await _taskmng_show_list(update, context, task_type, page)
        return

    if action == "del":
        task_type = parts[2]
        entity_id = int(parts[3])
        await _taskmng_show_delete_confirm(update, context, task_type, entity_id)
        return

    if action == "del_confirm":
        task_type = parts[2]
        entity_id = int(parts[3])
        await _taskmng_delete_entity(update, context, task_type, entity_id)
        return

    if action == "edit":
        task_type = parts[2]
        entity_id = int(parts[3])
        await _taskmng_show_edit_menu(update, context, task_type, entity_id)
        return

    if action == "edit_field":
        task_type = parts[2]
        entity_id = int(parts[3])
        field = parts[4] if len(parts) > 4 else ""
        await _taskmng_begin_edit_field(update, context, task_type, entity_id, field)
        return

    if action == "edit_inline":
        task_type = parts[2]
        entity_id = int(parts[3])
        await _taskmng_begin_edit_inline(update, context, task_type, entity_id)
        return

    if action == "cancel_edit":
        context.user_data.pop("taskmng_edit", None)
        await _taskmng_show_home(update, context)
        return

    await _taskmng_show_home(update, context)


async def _taskmng_show_list(update: Update, context: ContextTypes.DEFAULT_TYPE, task_type: str, page: int):
    q = update.callback_query
    user_id = update.effective_user.id
    chat_id = db.get_admin_active_chat(user_id)
    if not chat_id:
        await send_admin_menu(update, context)
        return

    tz = get_chat_tz(chat_id)
    today_str = datetime.now(tz).strftime("%d.%m.%Y")

    if task_type == "cyclic":
        items = db.get_all_cyclic_tasks(chat_id)
        title = "🔄 <b>Регулярные задания</b>"
    elif task_type == "event":
        items = db.get_all_event_tasks(chat_id)
        title = "🔥 <b>Разовые события</b>"
    elif task_type == "todo":
        items = db.get_upcoming_todos(chat_id)
        title = "📅 <b>Планы на день</b>"
    elif task_type == "oe_today":
        items = db.get_oe_tasks_for_date(chat_id, today_str)
        title = f"🛡 <b>ОЭ на сегодня</b> ({today_str})"
    elif task_type == "oe_all":
        items = db.get_all_oe_tasks(chat_id)
        title = f"🛡 <b>ОЭ — все задания кампании</b> ({len(items)} шт.)"
    else:
        items = []
        title = "📋 <b>Задания</b>"

    total = len(items)
    page = max(0, page)
    start = page * TASKMNG_PAGE_SIZE
    end = start + TASKMNG_PAGE_SIZE
    page_items = items[start:end]

    text = f"{title}\n\n"
    if not page_items:
        text += "Пусто.\n"
    else:
        text += f"Показано: <b>{start + 1}</b>–<b>{min(end, total)}</b> из <b>{total}</b>\n\n"
        for it in page_items:
            text += f"<code>[ID:{it['id']}]</code> {_taskmng_format_item(task_type, it)}\n\n"

    kb = []
    for it in page_items:
        row = [
            InlineKeyboardButton("✏️", callback_data=f"taskmng|edit|{task_type}|{it['id']}"),
            InlineKeyboardButton("🗑", callback_data=f"taskmng|del|{task_type}|{it['id']}"),
        ]
        kb.append(row)

    nav = []
    if start > 0:
        nav.append(InlineKeyboardButton("⬅️", callback_data=f"taskmng|list|{task_type}|{page-1}"))
    if end < total:
        nav.append(InlineKeyboardButton("➡️", callback_data=f"taskmng|list|{task_type}|{page+1}"))
    if nav:
        kb.append(nav)

    kb.append([InlineKeyboardButton("🔙 Назад", callback_data="taskmng|home")])
    await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)


async def _taskmng_show_delete_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE, task_type: str, entity_id: int):
    q = update.callback_query
    item = _taskmng_get_entity(task_type, entity_id)
    if not item:
        await q.edit_message_text("❌ Не найдено (возможно уже удалено).", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад", callback_data="taskmng|home")]]))
        return

    text = (
        "🗑 <b>Удалить?</b>\n\n"
        f"<code>ID:{entity_id}</code>\n{_taskmng_format_item(task_type, item)}\n\n"
        "<i>Это действие нельзя отменить.</i>"
    )
    kb = [
        [InlineKeyboardButton("✅ Да, удалить", callback_data=f"taskmng|del_confirm|{task_type}|{entity_id}")],
        [InlineKeyboardButton("❌ Отмена", callback_data=f"taskmng|edit|{task_type}|{entity_id}")],
    ]
    await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)


def _taskmng_get_entity(task_type: str, entity_id: int) -> Optional[dict]:
    if task_type == "cyclic":
        return db.get_cyclic_task_by_id(entity_id)
    if task_type == "event":
        return db.get_event_task_by_id(entity_id)
    if task_type == "todo":
        return db.get_todo_by_id(entity_id)
    if task_type in ("oe_today", "oe_all"):
        return db.get_oe_task_by_id(entity_id)
    return None


async def _taskmng_delete_entity(update: Update, context: ContextTypes.DEFAULT_TYPE, task_type: str, entity_id: int):
    q = update.callback_query
    item = _taskmng_get_entity(task_type, entity_id)
    if not item:
        await q.edit_message_text("❌ Не найдено (возможно уже удалено).", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад", callback_data="taskmng|home")]]))
        return

    # Удаление
    actor_id = q.from_user.id
    actor_name = q.from_user.full_name or q.from_user.username or f"ID:{actor_id}"
    if task_type == "cyclic":
        db.delete_cyclic_task(entity_id, actor_user_id=actor_id, actor_name=actor_name)
    elif task_type == "event":
        db.delete_event_task(entity_id, actor_user_id=actor_id, actor_name=actor_name)
    elif task_type == "todo":
        db.delete_todo(entity_id, actor_user_id=actor_id, actor_name=actor_name)
    elif task_type in ("oe_today", "oe_all"):
        db.delete_oe_task(entity_id, actor_user_id=actor_id, actor_name=actor_name)
    else:
        await _taskmng_show_home(update, context)
        return

    await q.edit_message_text(
        "✅ Удалено.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 В менеджер", callback_data="taskmng|home")]]),
        parse_mode=ParseMode.HTML,
    )


async def _taskmng_show_edit_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, task_type: str, entity_id: int):
    q = update.callback_query
    item = _taskmng_get_entity(task_type, entity_id)
    if not item:
        await q.edit_message_text("❌ Не найдено.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад", callback_data="taskmng|home")]]))
        return

    text = f"✏️ <b>Редактирование</b>\n\n<code>ID:{entity_id}</code>\n{_taskmng_format_item(task_type, item)}\n\nВыберите, что изменить:"

    kb = []
    if task_type == "cyclic":
        kb += [
            [InlineKeyboardButton("Название", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|name")],
            [InlineKeyboardButton("День недели", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|day_of_week")],
            [InlineKeyboardButton("Время начала", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|start_time")],
            [InlineKeyboardButton("Время конца", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|end_time")],
        ]
    elif task_type == "event":
        kb += [
            [InlineKeyboardButton("Название", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|name")],
            [InlineKeyboardButton("Дата", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|event_date")],
            [InlineKeyboardButton("Время", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|event_time")],
            [InlineKeyboardButton("Уведомления админам", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|admin_notify_minutes")],
            [InlineKeyboardButton("Уведомления игрокам", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|player_notify_minutes")],
        ]
    elif task_type == "todo":
        kb += [
            [InlineKeyboardButton("Время публикации", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|publish_time")],
            [InlineKeyboardButton("Текст", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|content")],
        ]
    elif task_type in ("oe_today", "oe_all"):
        kb += [
            [InlineKeyboardButton("Тип/название", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|name")],
            [InlineKeyboardButton("Время начала", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|start_time")],
            [InlineKeyboardButton("Время конца", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|end_time")],
            [InlineKeyboardButton("Дата", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|task_date")],
            [InlineKeyboardButton("Уведомления админам", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|admin_notify_minutes")],
            [InlineKeyboardButton("Уведомления игрокам", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|player_notify_minutes")],
            [InlineKeyboardButton("Статус (pending/completed/skipped)", callback_data=f"taskmng|edit_field|{task_type}|{entity_id}|status")],
        ]

    kb.append([InlineKeyboardButton("🧾 Редактировать текстом", callback_data=f"taskmng|edit_inline|{task_type}|{entity_id}")])
    kb.append([InlineKeyboardButton("🗑 Удалить", callback_data=f"taskmng|del|{task_type}|{entity_id}")])
    kb.append([InlineKeyboardButton("🔙 Назад", callback_data=f"taskmng|list|{task_type}|0")])
    await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)


async def _taskmng_begin_edit_field(update: Update, context: ContextTypes.DEFAULT_TYPE, task_type: str, entity_id: int, field: str):
    q = update.callback_query
    item = _taskmng_get_entity(task_type, entity_id)
    if not item:
        await q.edit_message_text("❌ Не найдено.")
        return

    context.user_data["taskmng_edit"] = {
        "mode": "field",
        "task_type": task_type,
        "entity_id": entity_id,
        "field": field,
    }

    current = item.get(field, "")
    hints = {
        "day_of_week": "Введите число 0–6 (0=Пн … 6=Вс).",
        "start_time": "Введите время в формате ЧЧ:ММ (например 19:00).",
        "end_time": "Введите время в формате ЧЧ:ММ (например 21:30).",
        "event_date": "Введите дату в формате ДД.ММ.ГГГГ (например 25.04.2026).",
        "event_time": "Введите время в формате ЧЧ:ММ.",
        "publish_time": "Введите время в формате ЧЧ:ММ.",
        "admin_notify_minutes": "Введите минуты через запятую, например 30,15,5 (или 0).",
        "player_notify_minutes": "Введите минуты через запятую, например 0 (или 10,5).",
        "status": "Введите pending / completed / skipped.",
        "task_date": "Введите дату в формате ДД.ММ.ГГГГ.",
        "name": "Введите новое название.",
        "content": "Отправьте новый текст (можно большой).",
    }
    prompt = (
        f"✏️ <b>Редактирование</b>\n\n"
        f"<code>ID:{entity_id}</code>\n"
        f"Поле: <b>{escape_html(field)}</b>\n"
        f"Текущее значение:\n<code>{escape_html(current)}</code>\n\n"
        f"{hints.get(field, 'Отправьте новое значение.')}"
    )
    kb = [[InlineKeyboardButton("❌ Отмена", callback_data=f"taskmng|edit|{task_type}|{entity_id}")]]
    await q.edit_message_text(prompt, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)


async def _taskmng_begin_edit_inline(update: Update, context: ContextTypes.DEFAULT_TYPE, task_type: str, entity_id: int):
    q = update.callback_query
    item = _taskmng_get_entity(task_type, entity_id)
    if not item:
        await q.edit_message_text("❌ Не найдено.")
        return

    context.user_data["taskmng_edit"] = {
        "mode": "inline",
        "task_type": task_type,
        "entity_id": entity_id,
    }

    template = ""
    if task_type == "cyclic":
        template = f"cyclic|{item['id']}|{item['day_of_week']}|{item['start_time']}|{item['end_time']}|{item['name']}"
    elif task_type == "event":
        template = f"event|{item['id']}|{item['event_date']}|{item['event_time']}|{item.get('admin_notify_minutes','30,15,5')}|{item.get('player_notify_minutes','0')}|{item['name']}"
    elif task_type == "todo":
        template = f"todo|{item['id']}|{item['date']}|{item['publish_time']}|{item['content']}"
    elif task_type in ("oe_today", "oe_all"):
        template = f"oe|{item['id']}|{item['task_date']}|{item['start_time']}|{item['end_time']}|{item.get('status','pending')}|{item['name']}"

    text = (
        "🧾 <b>Редактирование текстом</b>\n\n"
        "Скопируйте строку ниже, исправьте нужные поля и отправьте мне в чат.\n"
        "Поля разделяются символом <code>|</code>.\n\n"
        f"<code>{escape_html(template)}</code>"
    )
    kb = [[InlineKeyboardButton("❌ Отмена", callback_data=f"taskmng|edit|{task_type}|{entity_id}")]]
    await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)

# Базовые команды группы
async def cmd_setchat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type not in (Chat.GROUP, Chat.SUPERGROUP): return
    db.register_chat(chat.id, chat.title or "Группа")
    db.register_group_admin(update.effective_user.id, update.effective_user.username, update.effective_user.full_name)
    await update.message.reply_text("✅ Группа подключена к боту!")

async def cmd_set_oe_topic(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type not in (Chat.GROUP, Chat.SUPERGROUP): return
    if not update.effective_message.message_thread_id:
        await update.message.reply_text("Эту команду нужно писать внутри топика (темы)!")
        return
    db.set_chat_topic(chat.id, 'cyclic', update.effective_message.message_thread_id)
    await update.message.reply_text("✅ Эта тема установлена для уведомлений ОЭ / Цикличных заданий!")

async def cmd_set_event_topic(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type not in (Chat.GROUP, Chat.SUPERGROUP): return
    if not update.effective_message.message_thread_id:
        await update.message.reply_text("Эту команду нужно писать внутри топика (темы)!")
        return
    db.set_chat_topic(chat.id, 'event', update.effective_message.message_thread_id)
    await update.message.reply_text("✅ Эта тема установлена для разовых событий!")

async def cmd_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    chat_id = chat.id if chat.type in (Chat.GROUP, Chat.SUPERGROUP) else db.get_admin_active_chat(update.effective_user.id)
    if not chat_id: return

    tz = get_chat_tz(chat_id)
    now = datetime.now(tz)
    date_str = now.strftime("%d.%m.%Y")

    events = db.get_event_tasks_for_date(chat_id, date_str)
    oe = db.get_oe_tasks_for_date(chat_id, date_str)
    is_paused = db.is_oe_paused(chat_id)

    text = f"📅 <b>Расписание на сегодня</b> ({date_str})\n━━━━━━━━━━━━━━━━━━━━━━\n\n"
    if oe:
        text += "<b>🛡 Огненная Экспедиция:</b>"
        if is_paused:
            text += " <i>(на паузе)</i>"
        text += "\n"
        for t in oe:
            text += f"🛡 <code>{t['start_time']}-{t['end_time']}</code> ⚔️ {t['name']}\n"
        text += "\n"
    for t in events:
        text += f"🔥 <code>{t['event_time']}</code> ⚔️ {t['name']}\n"

    if not events and not oe: text += "😴 Заданий нет."
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)

async def cmd_week(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    chat_id = chat.id if chat.type in (Chat.GROUP, Chat.SUPERGROUP) else db.get_admin_active_chat(update.effective_user.id)
    if not chat_id: return

    tz = get_chat_tz(chat_id)
    now = datetime.now(tz)
    is_paused = db.is_oe_paused(chat_id)

    text = "📆 <b>Расписание на неделю</b>\n━━━━━━━━━━━━━━━━━━━━━━\n"
    if is_paused:
        text += "\n⚠️ <i>ОЭ на паузе (Военное положение)</i>\n"

    has_any = False
    for offset in range(7):
        day_dt = now + timedelta(days=offset)
        weekday = day_dt.weekday()
        date_str = day_dt.strftime("%d.%m.%Y")

        events = db.get_event_tasks_for_date(chat_id, date_str)
        oe = db.get_oe_tasks_for_date(chat_id, date_str)

        if not (events or oe):
            continue
        has_any = True

        header = f"\n📌 <b>{DAY_NAMES_FULL[weekday]} ({date_str})</b>\n"
        text += header
        for t in oe:
            text += f" 🛡 <code>{t['start_time']}-{t['end_time']}</code> ⚔️ {t['name']}\n"
        for t in events:
            text += f" 🔥 <code>{t['event_time']}</code> ⚔️ {t['name']}\n"

    if not has_any:
        text += "\n😴 На ближайшую неделю заданий нет."

    await update.message.reply_text(text, parse_mode=ParseMode.HTML)

# ─── Добавление Разового События (WIZARD) ───────────────────────────────────

async def ev_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    user_id = update.effective_user.id
    chat_id = db.get_admin_active_chat(user_id)
    if not chat_id:
        text = "⚠️ Сначала выберите группу через кнопку «🔄 Выбрать группу»."
        if q:
            await q.edit_message_text(text)
        else:
            await update.message.reply_text(text)
        return ConversationHandler.END
    context.user_data['ev_chat_id'] = chat_id
    _wizard_enter(context, 'ev')

    text = (
        "🔥 <b>Создание разового события</b>\n\n"
        "Шаг 1: Напишите текстом <b>название события</b> (например: <i>Нашествие духов</i>):"
    )
    if q:
        await q.edit_message_text(text, parse_mode=ParseMode.HTML)
    else:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)
    return EV_NAME

async def ev_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['ev_name'] = update.message.text
    await update.message.reply_text(
        "Шаг 2: Напишите <b>дату и время</b> события в формате <code>ДД.ММ ЧЧ:ММ</code> (например: <code>25.04 19:30</code>):",
        parse_mode=ParseMode.HTML
    )
    return EV_DATE

async def ev_date(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    try:
        dt = datetime.strptime(f"{text}.{datetime.now().year}", "%d.%m %H:%M.%Y")
        context.user_data['ev_date_str'] = dt.strftime("%d.%m.%Y")
        context.user_data['ev_time_str'] = dt.strftime("%H:%M")
    except ValueError:
        await update.message.reply_text("❌ Ошибка формата. Пожалуйста, используйте формат <code>ДД.ММ ЧЧ:ММ</code> (например: <code>25.04 19:30</code>):", parse_mode=ParseMode.HTML)
        return EV_DATE

    kb = [
        [InlineKeyboardButton("За 30, 15 и 5 минут", callback_data="30,15,5")],
        [InlineKeyboardButton("Только за 5 минут", callback_data="5")],
        [InlineKeyboardButton("Без уведомлений админам", callback_data="0")]
    ]
    await update.message.reply_text(
        "Шаг 3: Выберите <b>время уведомлений для администраторов</b> (до старта):",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.HTML
    )
    return EV_ADMIN_NOTIFY

async def ev_admin_notify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data.startswith(("menu|", "start_")): return ConversationHandler.END
    
    context.user_data['ev_admin_notif'] = q.data
    
    kb = [
        [InlineKeyboardButton("Только в момент старта", callback_data="0")],
        [InlineKeyboardButton("За 15 мин и в момент старта", callback_data="15,0")],
        [InlineKeyboardButton("✏️ Своё время", callback_data="custom")],
    ]
    await q.edit_message_text(
        "Шаг 4: Выберите <b>время уведомлений для игроков</b> (публично в группу):",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.HTML
    )
    return EV_PLAYER_NOTIFY

async def _ev_finalize(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    actor = update.effective_user
    actor_id = actor.id
    actor_name = actor.full_name or actor.username or f"ID:{actor_id}"
    db.add_event_task(
        ud['ev_chat_id'], ud['ev_name'], ud['ev_date_str'], ud['ev_time_str'],
        ud['ev_admin_notif'], ud['ev_player_notif'],
        actor_user_id=actor_id, actor_name=actor_name
    )
    _wizard_exit(context)
    kb = [[InlineKeyboardButton("Вернуться в меню", callback_data="menu|back")]]
    msg = "✅ Разовое событие успешно добавлено!"
    q = update.callback_query
    if q:
        await q.edit_message_text(msg, reply_markup=InlineKeyboardMarkup(kb))
    else:
        await update.message.reply_text(msg, reply_markup=InlineKeyboardMarkup(kb))
    return ConversationHandler.END


async def ev_player_notify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data.startswith(("menu|", "start_")): return ConversationHandler.END
    if q.data == "custom":
        await q.edit_message_text(
            "✏️ Введите <b>своё время</b> уведомлений игрокам через запятую (минуты до старта).\n\n"
            "Примеры:\n"
            "• <code>60</code> — за час\n"
            "• <code>30,10</code> — за 30 и 10 минут\n"
            "• <code>60,10,0</code> — за час, 10 минут и в момент старта",
            parse_mode=ParseMode.HTML,
        )
        return EV_PLAYER_NOTIFY_CUSTOM
    context.user_data['ev_player_notif'] = q.data
    return await _ev_finalize(update, context)


async def ev_player_notify_custom(update: Update, context: ContextTypes.DEFAULT_TYPE):
    parsed = _parse_minutes_csv(update.message.text or "")
    if parsed is None:
        await update.message.reply_text(
            "❌ Неверный формат. Введите числа через запятую в диапазоне 0–1440.\n"
            "Пример: <code>60,15,0</code>",
            parse_mode=ParseMode.HTML,
        )
        return EV_PLAYER_NOTIFY_CUSTOM
    context.user_data['ev_player_notif'] = ",".join(str(m) for m in parsed)
    return await _ev_finalize(update, context)

# ─── Добавление Цикличного События (WIZARD) ─────────────────────────────────

async def cyc_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    user_id = update.effective_user.id
    chat_id = db.get_admin_active_chat(user_id)
    if not chat_id:
        text = "⚠️ Сначала выберите группу через кнопку «🔄 Выбрать группу»."
        if q:
            await q.edit_message_text(text)
        else:
            await update.message.reply_text(text)
        return ConversationHandler.END
    context.user_data['cyc_chat_id'] = chat_id
    _wizard_enter(context, 'cyc')

    kb = []
    row = []
    for i, d in enumerate(DAY_NAMES_SHORT):
        row.append(InlineKeyboardButton(d, callback_data=str(i)))
        if len(row) == 4:
            kb.append(row)
            row = []
    if row: kb.append(row)
    
    text = "🔄 <b>Создание регулярного задания</b>\n\nШаг 1: Выберите <b>день недели</b>:"
    markup = InlineKeyboardMarkup(kb)
    if q:
        await q.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    else:
        await update.message.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    return CYC_DAY

async def cyc_day(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data.startswith(("menu|", "start_")): return ConversationHandler.END
    
    context.user_data['cyc_day'] = int(q.data)
    await q.edit_message_text("Шаг 2: Напишите <b>название</b> задания:", parse_mode=ParseMode.HTML)
    return CYC_NAME

async def cyc_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['cyc_name'] = update.message.text
    await update.message.reply_text("Шаг 3: Напишите <b>время начала</b> (<code>ЧЧ:ММ</code>):", parse_mode=ParseMode.HTML)
    return CYC_START

async def cyc_start_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['cyc_start'] = update.message.text.strip()
    await update.message.reply_text("Шаг 4: Напишите <b>время окончания</b> (<code>ЧЧ:ММ</code>):", parse_mode=ParseMode.HTML)
    return CYC_END

async def cyc_end_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['cyc_end'] = update.message.text.strip()
    kb = [
        [InlineKeyboardButton("За 30, 15 и 5 минут до конца", callback_data="30,15,5")],
        [InlineKeyboardButton("Только за 5 минут до конца", callback_data="5")],
        [InlineKeyboardButton("Без уведомлений админам", callback_data="0")],
    ]
    await update.message.reply_text(
        "Шаг 5: Выберите <b>время уведомлений админам</b> (до КОНЦА задания — пора ставить следующее):",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.HTML,
    )
    return CYC_ADMIN_NOTIFY

async def cyc_admin_notify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data.startswith(("menu|", "start_")): return ConversationHandler.END
    context.user_data['cyc_admin_notif'] = q.data
    kb = [
        [InlineKeyboardButton("Без уведомлений игрокам", callback_data="notify_none")],
        [InlineKeyboardButton("За 15 мин до старта", callback_data="15")],
        [InlineKeyboardButton("За 15 мин и в момент старта", callback_data="15,0")],
        [InlineKeyboardButton("Только в момент старта", callback_data="0")],
        [InlineKeyboardButton("✏️ Своё время", callback_data="custom")],
    ]
    await q.edit_message_text(
        "Шаг 6: Выберите <b>время уведомлений игрокам</b> (автопост в группу до СТАРТА):",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.HTML,
    )
    return CYC_PLAYER_NOTIFY

async def _cyc_finalize(update: Update, context: ContextTypes.DEFAULT_TYPE):
    _wizard_exit(context)
    ud = context.user_data
    actor = update.effective_user
    actor_id = actor.id
    actor_name = actor.full_name or actor.username or f"ID:{actor_id}"
    db.add_cyclic_task(
        ud['cyc_chat_id'],
        ud['cyc_day'],
        ud['cyc_name'],
        ud['cyc_start'],
        ud['cyc_end'],
        admin_notify=ud.get('cyc_admin_notif', '30,15,5'),
        player_notify=ud.get('cyc_player_notif', ''),
        actor_user_id=actor_id,
        actor_name=actor_name,
    )
    kb = [[InlineKeyboardButton("Вернуться в меню", callback_data="menu|back")]]
    msg = "✅ Регулярное задание сохранено!"
    q = update.callback_query
    if q:
        await q.edit_message_text(msg, reply_markup=InlineKeyboardMarkup(kb))
    else:
        await update.message.reply_text(msg, reply_markup=InlineKeyboardMarkup(kb))
    return ConversationHandler.END


async def cyc_player_notify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data.startswith(("menu|", "start_")): return ConversationHandler.END
    if q.data == "custom":
        await q.edit_message_text(
            "✏️ Введите <b>своё время</b> уведомлений игрокам через запятую (минуты до старта).\n\n"
            "Примеры:\n"
            "• <code>60</code> — за час\n"
            "• <code>30,10</code> — за 30 и 10 минут\n"
            "• <code>60,10,0</code> — за час, 10 минут и в момент старта",
            parse_mode=ParseMode.HTML,
        )
        return CYC_PLAYER_NOTIFY_CUSTOM
    context.user_data['cyc_player_notif'] = "" if q.data == "notify_none" else q.data
    return await _cyc_finalize(update, context)


async def cyc_player_notify_custom(update: Update, context: ContextTypes.DEFAULT_TYPE):
    parsed = _parse_minutes_csv(update.message.text or "")
    if parsed is None:
        await update.message.reply_text(
            "❌ Неверный формат. Введите числа через запятую в диапазоне 0–1440.\n"
            "Пример: <code>60,15,0</code>",
            parse_mode=ParseMode.HTML,
        )
        return CYC_PLAYER_NOTIFY_CUSTOM
    context.user_data['cyc_player_notif'] = ",".join(str(m) for m in parsed)
    return await _cyc_finalize(update, context)

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    _wizard_exit(context)
    if update.message: await update.message.reply_text("Отменено.")
    return ConversationHandler.END

# ─── Настройка ОЭ (WIZARD) ────────────────────────────────────────────────────
OE_START_DATE, OE_TZ, OE_TIME1, OE_SEQ1, OE_TIME2, OE_SEQ2, OE_ADMIN_NOTIFY, OE_ADMIN_NOTIFY_CUSTOM, OE_PLAYER_NOTIFY, OE_PLAYER_NOTIFY_CUSTOM = range(1, 11)
TPLEDIT_TIME, TPLEDIT_SEQ = range(40, 42)

# Кнопки для сборщика последовательности
OE_TASK_TYPES = ['Башни', 'Стражи', 'Титаны', 'ПВП', 'Золото']

async def oe_setup_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    user_id = update.effective_user.id
    chat_id = db.get_admin_active_chat(user_id)
    if not chat_id:
        text = "⚠️ Сначала выберите группу через кнопку «🔄 Выбрать группу»."
        if q:
            await q.edit_message_text(text)
        else:
            await update.message.reply_text(text)
        return ConversationHandler.END
    context.user_data['oe_chat_id'] = chat_id
    _wizard_enter(context, 'oe')

    text = (
        "🛡 <b>Настройка Огненной Экспедиции (21 день)</b>\n\n"
        "Шаг 1: Напишите дату старта ОЭ (понедельник первой недели) в формате <code>ДД.ММ.ГГГГ</code> (например: <code>15.04.2026</code>):"
    )
    if q:
        await q.edit_message_text(text, parse_mode=ParseMode.HTML)
    else:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)
    return OE_START_DATE

async def oe_setup_date(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    try:
        dt = datetime.strptime(text, "%d.%m.%Y")
        if dt.weekday() != 0:
            await update.message.reply_text("⚠️ Внимание: дата старта должна быть понедельником. Попробуйте еще раз в формате <code>ДД.ММ.ГГГГ</code>:", parse_mode=ParseMode.HTML)
            return OE_START_DATE
    except ValueError:
        await update.message.reply_text("❌ Ошибка формата. Попробуйте еще раз в формате <code>ДД.ММ.ГГГГ</code>:", parse_mode=ParseMode.HTML)
        return OE_START_DATE
        
    context.user_data['oe_start_date'] = text
    chat_id = context.user_data['oe_chat_id']
    chat = db.get_chat(chat_id)
    current_tz = chat.get('timezone', 'Europe/Moscow')
    
    await update.message.reply_text(
        f"Шаг 2: Введите <b>часовой пояс</b> (например <code>Europe/Moscow</code> или <code>Asia/Yekaterinburg</code>).\n"
        f"Текущий часовой пояс группы: <b>{current_tz}</b>.\n"
        f"Если хотите оставить текущий, просто напишите: <code>ок</code>",
        parse_mode=ParseMode.HTML
    )
    return OE_TZ

async def oe_setup_tz(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if text.lower() != 'ок':
        # Простая проверка на валидность tz (опционально можно добавить pytz)
        db.update_chat_timezone(context.user_data['oe_chat_id'], text)
        
    await update.message.reply_text(
        "Шаг 3: Введите <b>время начала первого задания</b> для ПЕРВЫХ 6 ДНЕЙ (Пн-Сб) в формате <code>ЧЧ:ММ</code> (например <code>08:00</code>):",
        parse_mode=ParseMode.HTML
    )
    return OE_TIME1

async def oe_setup_time1(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['oe_time1'] = update.message.text.strip()
    context.user_data['oe_seq1'] = []
    await _send_seq_builder(update, context, "ПЕРВЫХ 6 ДНЕЙ", 'oe_seq1')
    return OE_SEQ1

async def oe_setup_seq1(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data.startswith(("menu|", "start_")): return ConversationHandler.END
    
    if q.data == "seq_done":
        if not context.user_data['oe_seq1']:
            _wizard_exit(context)
            await q.edit_message_text("❌ Вы не выбрали ни одного задания. Попробуйте заново через меню.")
            return ConversationHandler.END
            
        await q.edit_message_text("✅ Шаблон для первых 6 дней сохранен!")
        await context.bot.send_message(
            chat_id=q.message.chat_id,
            text="Шаг 5: Введите <b>время начала первого задания</b> для ОСТАЛЬНЫХ 15 ДНЕЙ (со 2-й недели) в формате <code>ЧЧ:ММ</code> (например <code>03:00</code>):",
            parse_mode=ParseMode.HTML
        )
        return OE_TIME2
    elif q.data == "seq_clear":
        context.user_data['oe_seq1'] = []
    else:
        context.user_data['oe_seq1'].append(q.data.split("|")[1])
        
    await _send_seq_builder(update, context, "ПЕРВЫХ 6 ДНЕЙ", 'oe_seq1', is_edit=True)
    return OE_SEQ1

async def oe_setup_time2(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['oe_time2'] = update.message.text.strip()
    context.user_data['oe_seq2'] = []
    await _send_seq_builder(update, context, "ОСТАЛЬНЫХ 15 ДНЕЙ", 'oe_seq2')
    return OE_SEQ2

async def oe_setup_seq2(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data.startswith(("menu|", "start_")): return ConversationHandler.END
    
    if q.data == "seq_done":
        if not context.user_data['oe_seq2']:
            _wizard_exit(context)
            await q.edit_message_text("❌ Вы не выбрали ни одного задания. Попробуйте заново через меню.")
            return ConversationHandler.END

        # Шаблоны готовы — переходим к выбору уведомлений админам
        return await _oe_ask_admin_notify(update, context)
    elif q.data == "seq_clear":
        context.user_data['oe_seq2'] = []
    else:
        context.user_data['oe_seq2'].append(q.data.split("|")[1])

    await _send_seq_builder(update, context, "ОСТАЛЬНЫХ 15 ДНЕЙ", 'oe_seq2', is_edit=True)
    return OE_SEQ2


# ─── Настройка ОЭ: уведомления админам и игрокам ─────────────────────────────
async def _oe_ask_admin_notify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    text = (
        "🔔 <b>Уведомления администраторам</b>\n\n"
        "За сколько минут до старта каждого задания присылать DM админам?\n"
        "Эти же минуты используются для кнопок «Я принял / Я поставил»."
    )
    kb = [
        [InlineKeyboardButton("30, 15, 5 мин (по умолчанию)", callback_data="30,15,5")],
        [InlineKeyboardButton("15, 5 мин", callback_data="15,5")],
        [InlineKeyboardButton("Только в момент старта", callback_data="0")],
        [InlineKeyboardButton("Не уведомлять", callback_data="notify_none")],
        [InlineKeyboardButton("✏️ Своё время", callback_data="custom")],
    ]
    if q:
        await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    else:
        await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    return OE_ADMIN_NOTIFY


async def oe_admin_notify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data.startswith(("menu|", "start_")): return ConversationHandler.END
    if q.data == "custom":
        await q.edit_message_text(
            "✏️ Введите <b>минуты через запятую</b> для уведомлений админам.\n\n"
            "Примеры:\n"
            "• <code>60,30,10</code>\n"
            "• <code>45,15</code>\n"
            "• <code>0</code> — только в момент старта",
            parse_mode=ParseMode.HTML,
        )
        return OE_ADMIN_NOTIFY_CUSTOM
    context.user_data['oe_admin_notify'] = "" if q.data == "notify_none" else q.data
    return await _oe_ask_player_notify(update, context)


async def oe_admin_notify_custom(update: Update, context: ContextTypes.DEFAULT_TYPE):
    parsed = _parse_minutes_csv(update.message.text or "")
    if parsed is None:
        await update.message.reply_text(
            "❌ Неверный формат. Числа через запятую, 0–1440. Пример: <code>60,15,5</code>",
            parse_mode=ParseMode.HTML,
        )
        return OE_ADMIN_NOTIFY_CUSTOM
    context.user_data['oe_admin_notify'] = ",".join(str(m) for m in parsed)
    return await _oe_ask_player_notify(update, context)


async def _oe_ask_player_notify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    text = (
        "📣 <b>Анонсы игрокам в группу</b>\n\n"
        "За сколько минут до старта публиковать анонс задания в группу (или в топик ОЭ)?"
    )
    kb = [
        [InlineKeyboardButton("15, 0 мин (по умолчанию)", callback_data="15,0")],
        [InlineKeyboardButton("5 мин и в момент старта", callback_data="5,0")],
        [InlineKeyboardButton("Только в момент старта", callback_data="0")],
        [InlineKeyboardButton("Не публиковать", callback_data="notify_none")],
        [InlineKeyboardButton("✏️ Своё время", callback_data="custom")],
    ]
    if q:
        await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    else:
        await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    return OE_PLAYER_NOTIFY


async def oe_player_notify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data.startswith(("menu|", "start_")): return ConversationHandler.END
    if q.data == "custom":
        await q.edit_message_text(
            "✏️ Введите <b>минуты через запятую</b> для анонсов игрокам.\n\n"
            "Примеры:\n"
            "• <code>30,10,0</code>\n"
            "• <code>0</code> — только в момент старта",
            parse_mode=ParseMode.HTML,
        )
        return OE_PLAYER_NOTIFY_CUSTOM
    context.user_data['oe_player_notify'] = "" if q.data == "notify_none" else q.data
    return await _oe_finalize_setup(update, context)


async def oe_player_notify_custom(update: Update, context: ContextTypes.DEFAULT_TYPE):
    parsed = _parse_minutes_csv(update.message.text or "")
    if parsed is None:
        await update.message.reply_text(
            "❌ Неверный формат. Числа через запятую, 0–1440. Пример: <code>15,0</code>",
            parse_mode=ParseMode.HTML,
        )
        return OE_PLAYER_NOTIFY_CUSTOM
    context.user_data['oe_player_notify'] = ",".join(str(m) for m in parsed)
    return await _oe_finalize_setup(update, context)


async def _oe_finalize_setup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    q = update.callback_query
    # Запускаем генерацию
    from oe_templates import generate_oe_campaign
    generate_oe_campaign(
        ud['oe_chat_id'], ud['oe_start_date'],
        ud['oe_time1'], ud['oe_seq1'],
        ud['oe_time2'], ud['oe_seq2'], db,
        admin_notify=ud.get('oe_admin_notify', '30,15,5'),
        player_notify=ud.get('oe_player_notify', '15,0'),
    )
    # Сохраняем дату старта на chats (для последующих правок шаблона)
    try:
        db.update_oe_start(ud['oe_chat_id'], ud['oe_start_date'])
    except Exception:
        pass
    # Сохраняем оригинальный шаблон (время + последовательность) — для сброса дня к исходнику
    try:
        db.save_oe_template(
            ud['oe_chat_id'],
            ud['oe_time1'], ud['oe_seq1'],
            ud['oe_time2'], ud['oe_seq2'],
        )
    except Exception as e:
        logger.warning(f"save_oe_template failed: {e}")

    _wizard_exit(context)
    kb = [[InlineKeyboardButton("Вернуться в меню", callback_data="menu|back")]]
    msg = (
        "✅ Расписание Огненной Экспедиции на 21 день сгенерировано!\n\n"
        f"🔔 Уведомления админам: <code>{ud.get('oe_admin_notify','')}</code> мин\n"
        f"📣 Анонсы игрокам: <code>{ud.get('oe_player_notify','')}</code> мин\n\n"
        "Редактор — в меню «⚙️ Управление ОЭ»."
    )
    target_chat_id = (q.message.chat_id if q else update.effective_chat.id)
    await context.bot.send_message(
        chat_id=target_chat_id,
        text=msg,
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.HTML,
    )
    return ConversationHandler.END

async def _send_seq_builder(update: Update, context: ContextTypes.DEFAULT_TYPE, title: str, seq_key: str, is_edit: bool = False):
    seq = context.user_data.get(seq_key, [])
    seq_str = " -> ".join(seq) if seq else "Пока пусто"
    
    text = (
        f"🛠 <b>Сборка шаблона для {title}</b>\n\n"
        f"Ваш текущий список:\n<code>{seq_str}</code>\n\n"
        "Нажимайте на кнопки ниже, чтобы добавить задание в список. По окончании нажмите <b>«Готово»</b>."
    )
    
    kb = []
    row = []
    for t in OE_TASK_TYPES:
        row.append(InlineKeyboardButton(t, callback_data=f"seq_add|{t}"))
        if len(row) == 2:
            kb.append(row)
            row = []
    if row: kb.append(row)
    
    kb.append([
        InlineKeyboardButton("🗑 Очистить", callback_data="seq_clear"),
        InlineKeyboardButton("✅ Готово", callback_data="seq_done")
    ])
    
    markup = InlineKeyboardMarkup(kb)
    if is_edit:
        await update.callback_query.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    else:
        await update.message.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)

# ─── Управление ОЭ (Просмотр и пауза) ─────────────────────────────────────────

async def _show_oe_manage(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    user_id = update.effective_user.id
    chat_id = db.get_admin_active_chat(user_id)
    if not chat_id:
        msg = "⚠️ Сначала выберите группу в меню: <b>«🔄 Выбрать группу»</b>."
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад", callback_data="menu|back")]])
        if q:
            await q.edit_message_text(msg, parse_mode=ParseMode.HTML, reply_markup=markup)
        else:
            await update.message.reply_text(msg, parse_mode=ParseMode.HTML, reply_markup=markup)
        return
    
    tz = get_chat_tz(chat_id)
    now = datetime.now(tz)
    today_str = now.strftime("%d.%m.%Y")
    
    is_paused = db.is_oe_paused(chat_id)
    
    tasks = db.get_oe_tasks_for_date(chat_id, today_str)
    
    text = f"⚙️ <b>Управление ОЭ</b>\n\n📅 <b>Сегодня ({today_str}):</b>\n"
    if is_paused:
        text += "⚠️ <b>РАСПИСАНИЕ НА ПАУЗЕ (Военное положение)</b>\nУведомления приходить не будут.\n\n"

    if not tasks:
        text += "Нет активных заданий ОЭ на сегодня.\n"
        # Показать ближайший день с заданиями ОЭ (если кампания уже настроена)
        all_oe = db.get_all_oe_tasks(chat_id)
        future = [t for t in all_oe if datetime.strptime(t['task_date'], "%d.%m.%Y").date() >= now.date()]
        if future:
            next_date = future[0]['task_date']
            cnt_next = sum(1 for t in future if t['task_date'] == next_date)
            text += f"\n📆 Ближайший день с ОЭ: <b>{next_date}</b> ({cnt_next} заданий).\n"
            text += f"Всего в кампании: <b>{len(all_oe)}</b>. Посмотреть/редактировать все — «📋 Список» → «🛡 ОЭ — все 21 день»."
        else:
            text += "\nℹ️ Кампания ещё не настроена. Откройте «🛡 Настроить ОЭ» из главного меню."
    else:
        for t in tasks:
            status_ico = "✅" if t['status'] == 'completed' else "▶️"
            text += f"{status_ico} <code>{t['start_time']}</code> {t['name']} (ID:{t['id']})\n"

    text += "\nВыберите действие:"

    kb = []
    if is_paused:
        kb.append([InlineKeyboardButton("▶️ Возобновить расписание", callback_data="oemng|resume")])
    else:
        kb.append([InlineKeyboardButton("⏸ Пауза расписания (Война)", callback_data="oemng|pause")])

    kb.append([InlineKeyboardButton("✏️ Шаблон первых 6 дней", callback_data="oemng|edit_tpl|1")])
    kb.append([InlineKeyboardButton("✏️ Шаблон дней 7–21", callback_data="oemng|edit_tpl|2")])
    kb.append([InlineKeyboardButton("📅 Выбрать день для правки", callback_data="oemng|pick_day")])
    kb.append([InlineKeyboardButton("📋 Все задания (21 день)", callback_data="taskmng|list|oe_all|0")])
    kb.append([InlineKeyboardButton("🗑 Удалить задание на сегодня", callback_data="oemng|delete")])
    kb.append([InlineKeyboardButton("🔙 Назад", callback_data="menu|back")])
    
    if update.callback_query:
        try:
            await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        except Exception:
            pass # Игнорируем BadRequest (Message is not modified)
    else:
        await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)

async def oe_manage_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    parts = q.data.split("|")
    action = parts[1]
    
    chat_id = db.get_admin_active_chat(q.from_user.id)
    if not chat_id: return
    
    tz = get_chat_tz(chat_id)
    now = datetime.now(tz)
    today_str = now.strftime("%d.%m.%Y")
    
    if action == "pause":
        db.set_oe_paused(chat_id, True)
        await _show_oe_manage(update, context)
        
    elif action == "resume":
        # Показываем список всех невыполненных задач — пользователь сам выбирает,
        # какое ставить прямо сейчас. Остальные сдвинутся следом в исходном порядке.
        tasks = db.get_oe_tasks_for_date(chat_id, today_str)
        pending_tasks = [t for t in tasks if t['status'] not in ('completed', 'skipped', 'active')]
        if not pending_tasks:
            db.set_oe_paused(chat_id, False)
            await q.edit_message_text(
                "✅ Расписание возобновлено, но на сегодня невыполненных заданий не осталось.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 К управлению ОЭ", callback_data="menu|oe_manage")]]),
            )
            return
        text = (
            "▶️ <b>Возобновление расписания</b>\n\n"
            "Выберите задание, которое хотите поставить <b>прямо сейчас</b>.\n"
            "Остальные невыполненные задания сдвинутся следом в исходном порядке.\n"
            "Уже выполненные задания не трогаем."
        )
        kb = []
        for t in pending_tasks:
            label = f"▶️ {t['name']} (было {t['start_time']})"
            # usage: oemng|resume_pick|{task_id}
            kb.append([InlineKeyboardButton(label, callback_data=f"oemng|resume_pick|{t['id']}")])
        kb.append([InlineKeyboardButton("Отмена", callback_data="menu|oe_manage")])
        await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)

    elif action == "resume_pick":
        from oe_templates import TASK_TYPES
        try:
            picked_id = int(parts[2])
        except (IndexError, ValueError):
            await q.edit_message_text("⚠️ Неверные параметры.")
            return
        tasks = db.get_oe_tasks_for_date(chat_id, today_str)
        pending_tasks = [t for t in tasks if t['status'] not in ('completed', 'skipped', 'active')]
        picked = next((t for t in pending_tasks if t['id'] == picked_id), None)
        if not picked:
            await q.edit_message_text(
                "⚠️ Задание не найдено среди невыполненных. Возможно, оно уже выполнено.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 К управлению ОЭ", callback_data="menu|oe_manage")]]),
            )
            return
        # Новый порядок: picked первый, остальные — в исходном относительном порядке.
        rest = [t for t in pending_tasks if t['id'] != picked_id]
        new_order = [picked] + rest
        current_dt = now
        for t in new_order:
            duration = TASK_TYPES.get(t['name'], 150)
            start_str = current_dt.strftime('%H:%M')
            end_dt = current_dt + timedelta(minutes=duration)
            end_str = end_dt.strftime('%H:%M')
            db.update_oe_task_times(t['id'], start_str, end_str, today_str)
            current_dt = end_dt
        db.set_oe_paused(chat_id, False)
        first_name = picked['name']
        chat = db.get_chat(chat_id)
        thread_id = chat.get('cyclic_thread_id') if chat else None
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text=f"▶️ <b>Огненная Экспедиция возобновлена!</b>\n\n⚔️ Текущее задание: <b>{first_name}</b>",
                parse_mode=ParseMode.HTML,
                message_thread_id=thread_id,
            )
        except Exception:
            pass
        await _show_oe_manage(update, context)
        
    elif action == "delete":
        tasks = db.get_oe_tasks_for_date(chat_id, today_str)
        pending_tasks = [t for t in tasks if t['status'] not in ('completed', 'skipped')]
        if not pending_tasks:
            await q.edit_message_text("На сегодня нет заданий для удаления.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data="menu|oe_manage")]]))
            return
            
        text = "Выберите задание, которое нужно <b>удалить (пропустить)</b>. На его месте будет окно (пауза)."
        kb = []
        for t in pending_tasks:
            kb.append([InlineKeyboardButton(f"❌ {t['start_time']} - {t['name']}", callback_data=f"oemng|del_confirm|{t['id']}")])
        kb.append([InlineKeyboardButton("Отмена", callback_data="menu|oe_manage")])
        await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        
    elif action == "del_confirm":
        task_id = int(parts[2])
        db.delete_oe_task(task_id)
        await q.edit_message_text("✅ Задание удалено.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data="menu|oe_manage")]]))

    elif action == "pick_day":
        all_oe = db.get_all_oe_tasks(chat_id)
        if not all_oe:
            await q.edit_message_text(
                "ℹ️ Кампания ОЭ ещё не настроена.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад", callback_data="menu|oe_manage")]]),
            )
            return
        by_day = {}
        for t in all_oe:
            by_day.setdefault(t['day_num'], t['task_date'])
        kb = []
        row = []
        for n in range(1, 22):
            date_hint = by_day.get(n, "")
            label = f"Д{n}"
            row.append(InlineKeyboardButton(label, callback_data=f"oemng|day|{n}"))
            if len(row) == 7:
                kb.append(row); row = []
        if row: kb.append(row)
        kb.append([InlineKeyboardButton("🔙 Назад", callback_data="menu|oe_manage")])
        await q.edit_message_text(
            "📅 <b>Выберите день кампании</b> (Д1–Д21):\n"
            "• Д1–Д6 — первая неделя\n"
            "• Д7–Д21 — недели 2–3",
            reply_markup=InlineKeyboardMarkup(kb),
            parse_mode=ParseMode.HTML,
        )

    elif action == "day":
        n = int(parts[2])
        all_oe = db.get_all_oe_tasks(chat_id)
        day_tasks = [t for t in all_oe if t['day_num'] == n]
        if not day_tasks:
            await q.edit_message_text(
                f"День {n}: заданий нет.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 К выбору дня", callback_data="oemng|pick_day")]]),
            )
            return
        date_str = day_tasks[0]['task_date']
        text = f"🛡 <b>День {n}</b> — {date_str}\n\n"
        for t in day_tasks:
            status_ico = "✅" if t['status'] == 'completed' else ("⏭" if t['status'] == 'skipped' else "▶️")
            text += f"{status_ico} <code>[ID:{t['id']}]</code> <code>{t['start_time']}-{t['end_time']}</code> ⚔️ {escape_html(t['name'])}\n"
        kb = []
        for t in day_tasks:
            kb.append([
                InlineKeyboardButton(f"✏️ {t['start_time']} {t['name']}", callback_data=f"taskmng|edit|oe_all|{t['id']}"),
                InlineKeyboardButton("🗑", callback_data=f"taskmng|del|oe_all|{t['id']}"),
            ])
        kb.append([InlineKeyboardButton("🔄 Сбросить этот день к шаблону", callback_data=f"oemng|reset_day|{n}")])
        kb.append([InlineKeyboardButton("🔙 К выбору дня", callback_data="oemng|pick_day")])
        kb.append([InlineKeyboardButton("🔙 К управлению ОЭ", callback_data="menu|oe_manage")])
        await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)

    elif action == "reset_day":
        n = int(parts[2])
        tpl = db.get_oe_template(chat_id)
        if not tpl:
            await q.edit_message_text(
                "⚠️ Оригинальный шаблон не сохранён (ОЭ настраивалась до обновления).\n"
                "Настройте заново: «🛡 Настроить ОЭ» — шаблон сохранится и будет доступен для сброса.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 К выбору дня", callback_data="oemng|pick_day")]]),
            )
            return
        chat_row = db.get_chat(chat_id) or {}
        start_date_str = chat_row.get('oe_start_date')
        if not start_date_str:
            await q.edit_message_text(
                "⚠️ Не известна дата старта ОЭ — нельзя пересчитать день.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 К выбору дня", callback_data="oemng|pick_day")]]),
            )
            return
        from datetime import datetime as _dt
        from oe_templates import calc_schedule
        start_dt = _dt.strptime(start_date_str, "%d.%m.%Y")
        date_of_day = (start_dt + timedelta(days=n - 1)).strftime("%d.%m.%Y")
        week_num = ((n - 1) // 7) + 1
        # Определяем какой шаблон применить: дни 1-6 → шаблон 1, 7-21 → шаблон 2
        if n <= 6:
            tpl_start, tpl_seq = tpl['week1_start'], tpl['week1_seq']
        else:
            tpl_start, tpl_seq = tpl['week2_start'], tpl['week2_seq']
        if not tpl_start or not tpl_seq:
            await q.edit_message_text(
                "⚠️ Шаблон повреждён (нет времени/последовательности).",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 К выбору дня", callback_data="oemng|pick_day")]]),
            )
            return
        # Сохраняем notify из любого существующего задания этого дня (если есть)
        all_oe = db.get_all_oe_tasks(chat_id)
        samples = [t for t in all_oe if t['day_num'] == n]
        admin_notify = (samples[0].get('admin_notify_minutes') if samples else None) or '30,15,5'
        player_notify = (samples[0].get('player_notify_minutes') if samples else None) or '15,0'
        # Удаляем и пересоздаём
        try:
            db.delete_oe_tasks_by_day_range(chat_id, n, n)
        except Exception as e:
            logger.warning(f"reset_day delete failed: {e}")
        tasks_tmpl = calc_schedule(tpl_start, tpl_seq)
        for t in tasks_tmpl:
            db.add_oe_task(
                chat_id=chat_id,
                name=t['name'],
                task_date=date_of_day,
                start_time=t['start_time'],
                end_time=t['end_time'],
                week_num=week_num,
                day_num=n,
                admin_notify=admin_notify,
                player_notify=player_notify,
            )
        await q.edit_message_text(
            f"✅ День {n} ({date_of_day}) сброшен к оригинальному шаблону.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📅 К выбору дня", callback_data="oemng|pick_day")],
                [InlineKeyboardButton("🔙 К управлению ОЭ", callback_data="menu|oe_manage")],
            ]),
        )


# ─── Редактор шаблона ОЭ (первые 6 / 7–21) ────────────────────────────────────
async def oe_tpledit_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    parts = q.data.split("|")
    tpl_num = int(parts[2])
    user_id = update.effective_user.id
    chat_id = db.get_admin_active_chat(user_id)
    if not chat_id:
        await q.edit_message_text("⚠️ Сначала выберите группу.")
        return ConversationHandler.END

    all_oe = db.get_all_oe_tasks(chat_id)
    if not all_oe:
        await q.edit_message_text(
            "ℹ️ Кампания ОЭ ещё не настроена. Откройте «🛡 Настроить ОЭ».",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад", callback_data="menu|oe_manage")]]),
        )
        return ConversationHandler.END

    context.user_data['tpledit_chat_id'] = chat_id
    context.user_data['tpledit_num'] = tpl_num
    context.user_data['tpledit_seq'] = []
    _wizard_enter(context, 'tpledit')

    day_from, day_to = (1, 6) if tpl_num == 1 else (7, 21)
    samples = [t for t in all_oe if day_from <= t['day_num'] <= day_to]
    current_time = samples[0]['start_time'] if samples else '—'
    label = "первых 6 дней (Д1–Д6)" if tpl_num == 1 else "дней 7–21 (Д7–Д21)"

    await q.edit_message_text(
        f"✏️ <b>Редактирование шаблона {label}</b>\n\n"
        f"Текущее время старта первого задания дня: <b>{current_time}</b>\n\n"
        f"<b>Шаг 1.</b> Введите новое <b>время начала</b> в формате <code>ЧЧ:ММ</code> "
        f"(например <code>08:00</code>). Напишите <code>ок</code> — оставить текущее.",
        parse_mode=ParseMode.HTML,
    )
    return TPLEDIT_TIME


async def oe_tpledit_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()
    chat_id = context.user_data['tpledit_chat_id']
    tpl_num = context.user_data['tpledit_num']
    if text.lower() == "ок":
        day_from, day_to = (1, 6) if tpl_num == 1 else (7, 21)
        all_oe = db.get_all_oe_tasks(chat_id)
        samples = [t for t in all_oe if day_from <= t['day_num'] <= day_to]
        if not samples:
            await update.message.reply_text("❌ Нечего оставить — диапазон пуст. Введите время ЧЧ:ММ:")
            return TPLEDIT_TIME
        context.user_data['tpledit_time'] = samples[0]['start_time']
    else:
        try:
            datetime.strptime(text, "%H:%M")
        except ValueError:
            await update.message.reply_text("❌ Формат ЧЧ:ММ. Попробуйте ещё раз:")
            return TPLEDIT_TIME
        context.user_data['tpledit_time'] = text
    await _send_tpledit_seq_builder(update, context)
    return TPLEDIT_SEQ


async def _send_tpledit_seq_builder(update: Update, context: ContextTypes.DEFAULT_TYPE, is_edit: bool = False):
    seq = context.user_data.get('tpledit_seq', [])
    tpl_num = context.user_data.get('tpledit_num')
    label = "первых 6 дней" if tpl_num == 1 else "дней 7–21"
    text = (
        f"✏️ <b>Шаблон {label}</b>\n"
        f"Время старта: <b>{context.user_data.get('tpledit_time')}</b>\n\n"
        f"<b>Шаг 2.</b> Соберите последовательность заданий (кликайте по кнопкам).\n\n"
        f"Собрано: "
    )
    text += (" → ".join(seq) if seq else "<i>пусто</i>") + "\n\n"
    text += "Когда готово — «✅ Готово (сохранить)»."

    kb = []
    row = []
    for tt in OE_TASK_TYPES:
        row.append(InlineKeyboardButton(tt, callback_data=f"tpledit|add|{tt}"))
        if len(row) == 2:
            kb.append(row); row = []
    if row: kb.append(row)
    kb.append([InlineKeyboardButton("↩️ Убрать последнее", callback_data="tpledit|pop"),
               InlineKeyboardButton("🗑 Очистить", callback_data="tpledit|clear")])
    kb.append([InlineKeyboardButton("✅ Готово (сохранить)", callback_data="tpledit|done")])
    kb.append([InlineKeyboardButton("❌ Отмена", callback_data="tpledit|cancel")])
    markup = InlineKeyboardMarkup(kb)
    if is_edit and update.callback_query:
        try:
            await update.callback_query.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
        except Exception:
            pass
    else:
        await update.message.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)


async def oe_tpledit_seq(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    parts = q.data.split("|")
    action = parts[1] if len(parts) > 1 else ""

    if action == "add" and len(parts) >= 3:
        context.user_data.setdefault('tpledit_seq', []).append(parts[2])
    elif action == "pop":
        seq = context.user_data.get('tpledit_seq', [])
        if seq: seq.pop()
    elif action == "clear":
        context.user_data['tpledit_seq'] = []
    elif action == "cancel":
        _wizard_exit(context)
        await q.edit_message_text(
            "Отменено.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 К управлению ОЭ", callback_data="menu|oe_manage")]]),
        )
        return ConversationHandler.END
    elif action == "done":
        seq = context.user_data.get('tpledit_seq', [])
        if not seq:
            await q.answer("Добавьте хотя бы одно задание", show_alert=True)
            return TPLEDIT_SEQ
        await _oe_apply_tpledit(update, context)
        _wizard_exit(context)
        return ConversationHandler.END

    await _send_tpledit_seq_builder(update, context, is_edit=True)
    return TPLEDIT_SEQ


async def _oe_apply_tpledit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from oe_templates import calc_schedule
    q = update.callback_query
    chat_id = context.user_data['tpledit_chat_id']
    tpl_num = context.user_data['tpledit_num']
    start_time = context.user_data['tpledit_time']
    seq = context.user_data['tpledit_seq']

    day_from, day_to = (1, 6) if tpl_num == 1 else (7, 21)

    # Определяем дату старта кампании
    chat = db.get_chat(chat_id) or {}
    start_date_str = chat.get('oe_start_date')
    all_oe = db.get_all_oe_tasks(chat_id)
    if not start_date_str:
        day1 = [t for t in all_oe if t['day_num'] == 1]
        if day1:
            start_date_str = day1[0]['task_date']
    if not start_date_str:
        await q.edit_message_text(
            "❌ Не удалось определить дату старта кампании. Перезапустите «🛡 Настроить ОЭ».",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад", callback_data="menu|oe_manage")]]),
        )
        return

    # Сохраняем настройки уведомлений из уже существующих задач (не меняем)
    samples = [t for t in all_oe if day_from <= t['day_num'] <= day_to]
    admin_notify = (samples[0].get('admin_notify_minutes') if samples else None) or '30,15,5'
    player_notify = (samples[0].get('player_notify_minutes') if samples else None) or '15,0'

    start_dt = datetime.strptime(start_date_str, "%d.%m.%Y")
    db.delete_oe_tasks_by_day_range(chat_id, day_from, day_to)

    tasks_tmpl = calc_schedule(start_time, seq)
    for day_num in range(day_from, day_to + 1):
        date_of_day = (start_dt + timedelta(days=day_num - 1)).strftime("%d.%m.%Y")
        week_num = ((day_num - 1) // 7) + 1
        for t in tasks_tmpl:
            db.add_oe_task(
                chat_id=chat_id,
                name=t['name'],
                task_date=date_of_day,
                start_time=t['start_time'],
                end_time=t['end_time'],
                week_num=week_num,
                day_num=day_num,
                admin_notify=admin_notify,
                player_notify=player_notify,
            )

    label = "первых 6 дней" if tpl_num == 1 else "дней 7–21"
    total_days = day_to - day_from + 1
    await q.edit_message_text(
        f"✅ Шаблон {label} обновлён.\nСоздано {total_days * len(seq)} заданий "
        f"({total_days} дн × {len(seq)} задач).",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📋 Все задания (21 день)", callback_data="taskmng|list|oe_all|0")],
            [InlineKeyboardButton("🔙 К управлению ОЭ", callback_data="menu|oe_manage")],
        ]),
    )

# ─── Меню «План на день» ────────────────────────────────────────────────────

async def _show_daily_plan_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    user_id = update.effective_user.id
    chat_id = db.get_admin_active_chat(user_id)
    if not chat_id:
        text = "⚠️ Сначала выберите группу."
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад", callback_data="menu|back")]])
        if q:
            await q.edit_message_text(text, reply_markup=markup)
        else:
            await update.message.reply_text(text, reply_markup=markup)
        return

    # Показываем запланированные планы
    todos = db.get_upcoming_todos(chat_id)
    text = "📅 <b>Планы на день</b>\n\n"
    if todos:
        for t in todos:
            text += f"⏰ <code>{t['publish_time']}</code> ({t['date']}):\n{t['content'][:80]}…\n[ID:{t['id']}]\n\n"
    else:
        text += "Нет запланированных планов.\n\n"

    ai_hint = ""
    if GROQ_API_KEY or NVIDIA_API_KEY:
        ai_hint = "\n💡 Вы можете <b>надиктовать голосовое сообщение</b> или написать текст — бот распознает его и создаст план автоматически!"
    else:
        ai_hint = "\n⚠️ AI не настроен. Добавьте переменную GROQ_API_KEY для работы голоса."

    text += ai_hint

    kb = [
        [InlineKeyboardButton("✏️ Написать план вручную", callback_data="plan|manual")],
        [InlineKeyboardButton("🗑 Удалить план", callback_data="plan|delete_list")] if todos else [],
        [InlineKeyboardButton("🔙 Назад", callback_data="menu|back")]
    ]
    kb = [row for row in kb if row]  # убираем пустые строки

    markup = InlineKeyboardMarkup(kb)
    if q:
        await q.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    else:
        await update.message.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)


async def daily_plan_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обрабатывает кнопки в меню плана на день."""
    q = update.callback_query
    await q.answer()
    action = q.data.split("|")[1]
    chat_id = db.get_admin_active_chat(q.from_user.id)
    if not chat_id:
        return

    if action == "manual":
        context.user_data['plan_chat_id'] = chat_id
        context.user_data['plan_state'] = 'waiting_text'
        await q.edit_message_text(
            "✏️ <b>Создание плана на день</b>\n\n"
            "Напишите текст плана. Вы можете писать в свободной форме — "
            "бот оформит его красиво.\n\n"
            "<i>Или нажмите отмену, чтобы вернуться.</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Отмена", callback_data="menu|daily_plan")]])
        )

    elif action == "delete_list":
        todos = db.get_upcoming_todos(chat_id)
        if not todos:
            await q.edit_message_text("Нет планов для удаления.")
            return
        kb = [[InlineKeyboardButton(f"🗑 {t['date']} {t['publish_time']}", callback_data=f"plan|del|{t['id']}")]
              for t in todos]
        kb.append([InlineKeyboardButton("🔙 Назад", callback_data="menu|daily_plan")])
        await q.edit_message_text(
            "Выберите план для удаления:",
            reply_markup=InlineKeyboardMarkup(kb)
        )

    elif action == "del":
        todo_id = int(q.data.split("|")[2])
        db.delete_todo(todo_id)
        await q.edit_message_text(
            "✅ План удалён.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад", callback_data="menu|daily_plan")]])
        )

    elif action == "confirm":
        # plan_data|confirm|HH:MM — подтверждаем сохранение
        parts = q.data.split("|")
        publish_time = parts[2] if len(parts) > 2 else "08:00"
        plan_text = context.user_data.get('pending_plan_text', '')
        if not plan_text:
            await q.edit_message_text("⚠️ Текст плана не найден. Попробуйте заново.")
            return

        tz = get_chat_tz(chat_id)
        today = datetime.now(tz).strftime("%d.%m.%Y")
        plan_text_final = plan_text.replace("{date}", today)

        actor_id = q.from_user.id
        actor_name = q.from_user.full_name or q.from_user.username or f"ID:{actor_id}"
        db.add_todo(chat_id, today, publish_time, plan_text_final, actor_user_id=actor_id, actor_name=actor_name)
        context.user_data.pop('pending_plan_text', None)
        context.user_data.pop('plan_state', None)

        await q.edit_message_text(
            f"✅ <b>План сохранён!</b>\nОн будет опубликован в <code>{publish_time}</code>.\n\n"
            f"Предпросмотр:\n{plan_text_final[:300]}…",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 В меню", callback_data="menu|daily_plan")]])
        )

    elif action == "send_now":
        plan_text = context.user_data.get('pending_plan_text', '')
        if not plan_text:
            await q.edit_message_text("⚠️ Текст плана не найден.")
            return

        tz = get_chat_tz(chat_id)
        today = datetime.now(tz).strftime("%d.%m.%Y")
        plan_text_final = plan_text.replace("{date}", today)

        chat_row = db.get_chat(chat_id)
        thread_id = chat_row.get('cyclic_thread_id') if chat_row else None

        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text=f"📋 <b>ПЛАН НА ДЕНЬ</b>\n\n{plan_text_final}",
                parse_mode=ParseMode.HTML,
                message_thread_id=thread_id
            )
            context.user_data.pop('pending_plan_text', None)
            context.user_data.pop('plan_state', None)
            await q.edit_message_text(
                "✅ <b>План опубликован в группу!</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 В меню", callback_data="menu|daily_plan")]])
            )
        except Exception as e:
            await q.edit_message_text(
                f"⚠️ Ошибка публикации: {e}\n\nПроверьте, что бот — администратор группы.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 В меню", callback_data="menu|daily_plan")]])
            )


async def _save_plan_and_confirm(update_or_query, context, plan_text: str, publish_time: str):
    """Показывает превью плана и кнопки 'Отправить сейчас' / 'Запланировать'."""
    context.user_data['pending_plan_text'] = plan_text
    context.user_data['plan_state'] = 'confirming'

    preview = plan_text[:400] + ("…" if len(plan_text) > 400 else "")
    text = (
        f"📋 <b>Предпросмотр плана:</b>\n\n{preview}\n\n"
        f"Что сделать с этим планом?"
    )
    kb = [
        [InlineKeyboardButton("📤 Отправить сейчас", callback_data="plan|send_now")],
        [InlineKeyboardButton(f"⏰ Запланировать на {publish_time}", callback_data=f"plan|confirm|{publish_time}")],
        [InlineKeyboardButton("❌ Отмена", callback_data="menu|daily_plan")]
    ]
    markup = InlineKeyboardMarkup(kb)

    if isinstance(update_or_query, Update):
        await update_or_query.message.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    else:
        # это callback_query
        await update_or_query.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)


# ─── Обработчик текстовых и голосовых сообщений от администраторов ───────────

async def handle_admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != Chat.PRIVATE:
        return
    if not await is_admin(update, context):
        return

    # Не триггерить AI/план, пока активен мастер (ev/cyc/oe) — их шаги обрабатывает ConversationHandler.
    if context.user_data.get('active_wizard'):
        return

    text = (update.message.text or "").strip()

    if text in REPLY_KB_TEXT_SET:
        return

    # ── Менеджер заданий: редактирование (ожидаем ввод значения) ──────────────
    edit_state = context.user_data.get("taskmng_edit")
    if edit_state:
        try:
            await _taskmng_handle_text_edit(update, context, text, edit_state)
        except Exception as e:
            await update.message.reply_text(
                f"⚠️ Не удалось применить изменения: {e}\n\nПопробуйте ещё раз или нажмите «Отмена».",
                parse_mode=ParseMode.HTML,
            )
        return

    # ── AI визард: ожидаем ввод для редактирования поля ───────────────────────
    wiz = context.user_data.get('ai_wizard')
    if wiz and wiz.get('awaiting_field'):
        handled = await _ai_wiz_handle_field_input(update, context, text)
        if handled:
            return

    state = context.user_data.get('plan_state')
    if state == 'waiting_text':
        await _process_plan_text(update, context, text)
        return

    # ── AI только по кнопке «⚡ Быстрая задача» ──────────────────────────────
    if not context.user_data.get('ai_quick_mode'):
        return

    if not (NVIDIA_API_KEY or GROQ_API_KEY):
        return

    thinking_msg = await update.message.reply_text("🤖 Анализирую…")
    try:
        chat_id = db.get_admin_active_chat(update.effective_user.id)
        # Инициализируем wizard state (stage=review — транскрипт-шага нет для текста)
        context.user_data['ai_wizard'] = {
            'stage': 'review',
            'transcript': text,
            'chat_id': chat_id,
            'draft': None,
            'awaiting_field': None,
            'msg_id': thinking_msg.message_id,
        }
        await _ai_wiz_run_analyze(context, thinking_msg, text, chat_id)
    except Exception as e:
        await thinking_msg.edit_text(f"⚠️ Ошибка AI: {e}")
        context.user_data.pop('ai_wizard', None)


async def _taskmng_handle_text_edit(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str, edit_state: dict):
    """
    Обработка текстового ввода для менеджера заданий.
    edit_state:
      - mode=field: task_type, entity_id, field
      - mode=inline: task_type, entity_id
    """
    mode = edit_state.get("mode")
    task_type = edit_state.get("task_type")
    entity_id = int(edit_state.get("entity_id"))

    def _parse_time(val: str) -> str:
        val = val.strip()
        dt = datetime.strptime(val, "%H:%M")
        return dt.strftime("%H:%M")

    def _parse_date(val: str) -> str:
        val = val.strip()
        dt = datetime.strptime(val, "%d.%m.%Y")
        return dt.strftime("%d.%m.%Y")

    def _parse_day(val: str) -> int:
        v = int(val.strip())
        if v < 0 or v > 6:
            raise ValueError("день недели должен быть 0..6")
        return v

    def _parse_minutes_csv(val: str) -> str:
        val = val.strip()
        if val == "":
            raise ValueError("пусто")
        parts = [p.strip() for p in val.split(",") if p.strip() != ""]
        nums = []
        for p in parts:
            n = int(p)
            if n < 0 or n > 1440:
                raise ValueError("минуты должны быть 0..1440")
            nums.append(str(n))
        return ",".join(nums) if nums else "0"

    if mode == "field":
        field = edit_state.get("field")
        updates = {}
        actor_id = update.effective_user.id
        actor_name = update.effective_user.full_name or update.effective_user.username or f"ID:{actor_id}"

        if task_type == "cyclic":
            if field == "day_of_week":
                updates[field] = _parse_day(text)
            elif field in ("start_time", "end_time"):
                updates[field] = _parse_time(text)
            elif field == "name":
                updates[field] = text.strip()
            else:
                raise ValueError("неподдерживаемое поле")
            db.update_cyclic_task(entity_id, actor_user_id=actor_id, actor_name=actor_name, **updates)

        elif task_type == "event":
            if field == "event_date":
                updates[field] = _parse_date(text)
            elif field == "event_time":
                updates[field] = _parse_time(text)
            elif field == "name":
                updates[field] = text.strip()
            elif field == "admin_notify_minutes":
                updates[field] = _parse_minutes_csv(text)
            elif field == "player_notify_minutes":
                updates[field] = _parse_minutes_csv(text)
            else:
                raise ValueError("неподдерживаемое поле")
            db.update_event_task(entity_id, actor_user_id=actor_id, actor_name=actor_name, **updates)

        elif task_type == "todo":
            if field == "publish_time":
                updates[field] = _parse_time(text)
            elif field == "content":
                updates[field] = text
            else:
                raise ValueError("неподдерживаемое поле")
            db.update_todo(entity_id, actor_user_id=actor_id, actor_name=actor_name, **updates)

        elif task_type in ("oe_today", "oe_all"):
            if field == "task_date":
                updates[field] = _parse_date(text)
            elif field in ("start_time", "end_time"):
                updates[field] = _parse_time(text)
            elif field == "name":
                updates[field] = text.strip()
            elif field == "status":
                val = text.strip().lower()
                if val not in ("pending", "completed", "skipped"):
                    raise ValueError("статус: pending/completed/skipped")
                updates[field] = val
            elif field in ("admin_notify_minutes", "player_notify_minutes"):
                parsed = _parse_minutes_csv(text)
                if parsed is None:
                    raise ValueError("минуты через запятую, 0–1440")
                updates[field] = ",".join(str(m) for m in parsed)
            else:
                raise ValueError("неподдерживаемое поле")
            db.update_oe_task(entity_id, actor_user_id=actor_id, actor_name=actor_name, **updates)

        else:
            raise ValueError("неизвестный тип")

        # Сбрасываем состояние и возвращаемся к меню редактирования
        context.user_data.pop("taskmng_edit", None)
        await update.message.reply_text(
            "✅ Изменения сохранены.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад к редактированию", callback_data=f"taskmng|edit|{task_type}|{entity_id}")]]),
            parse_mode=ParseMode.HTML,
        )
        return

    if mode == "inline":
        actor_id = update.effective_user.id
        actor_name = update.effective_user.full_name or update.effective_user.username or f"ID:{actor_id}"
        # Ожидаем строку с |
        raw = text.strip()
        parts = [p.strip() for p in raw.split("|")]
        if len(parts) < 3:
            raise ValueError("строка слишком короткая")

        kind = parts[0]
        try:
            parsed_id = int(parts[1])
        except Exception:
            raise ValueError("неверный ID")
        if parsed_id != entity_id:
            raise ValueError("ID не совпадает с выбранным элементом")

        if task_type == "cyclic" and kind == "cyclic":
            if len(parts) < 6:
                raise ValueError("ожидаю: cyclic|id|day|start|end|name")
            db.update_cyclic_task(
                entity_id,
                actor_user_id=actor_id,
                actor_name=actor_name,
                day_of_week=_parse_day(parts[2]),
                start_time=_parse_time(parts[3]),
                end_time=_parse_time(parts[4]),
                name="|".join(parts[5:]).strip(),
            )
        elif task_type == "event" and kind == "event":
            if len(parts) < 7:
                raise ValueError("ожидаю: event|id|date|time|admin_notify|player_notify|name")
            db.update_event_task(
                entity_id,
                actor_user_id=actor_id,
                actor_name=actor_name,
                event_date=_parse_date(parts[2]),
                event_time=_parse_time(parts[3]),
                admin_notify_minutes=_parse_minutes_csv(parts[4]),
                player_notify_minutes=_parse_minutes_csv(parts[5]),
                name="|".join(parts[6:]).strip(),
            )
        elif task_type == "todo" and kind == "todo":
            if len(parts) < 5:
                raise ValueError("ожидаю: todo|id|date|publish_time|content")
            db.update_todo(
                entity_id,
                actor_user_id=actor_id,
                actor_name=actor_name,
                date=_parse_date(parts[2]),
                publish_time=_parse_time(parts[3]),
                content="|".join(parts[4:]),
            )
        elif task_type in ("oe_today", "oe_all") and kind in ("oe", "oe_today", "oe_all"):
            if len(parts) < 7:
                raise ValueError("ожидаю: oe|id|date|start|end|status|name")
            status = parts[5].strip().lower()
            if status not in ("pending", "completed", "skipped"):
                raise ValueError("статус: pending/completed/skipped")
            db.update_oe_task(
                entity_id,
                actor_user_id=actor_id,
                actor_name=actor_name,
                task_date=_parse_date(parts[2]),
                start_time=_parse_time(parts[3]),
                end_time=_parse_time(parts[4]),
                status=status,
                name="|".join(parts[6:]).strip(),
            )
        else:
            raise ValueError("тип строки не совпадает")

        context.user_data.pop("taskmng_edit", None)
        await update.message.reply_text(
            "✅ Изменения сохранены.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад к редактированию", callback_data=f"taskmng|edit|{task_type}|{entity_id}")]]),
            parse_mode=ParseMode.HTML,
        )
        return

    raise ValueError("неизвестный режим редактирования")


async def handle_admin_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != Chat.PRIVATE:
        return
    if not await is_admin(update, context):
        return

    if not GROQ_API_KEY and not NVIDIA_API_KEY:
        await update.message.reply_text(
            "⚠️ Голосовые сообщения недоступны — AI не настроен.\n"
            "Добавьте переменную <code>GROQ_API_KEY</code> (рекомендуется) или <code>NVIDIA_API_KEY</code> на Railway.",
            parse_mode=ParseMode.HTML
        )
        return

    # ── AI только по кнопке «⚡ Быстрая задача» ──────────────────────────────
    if not context.user_data.get('ai_quick_mode'):
        await update.message.reply_text(
            "🎙 Чтобы продиктовать задачу, сначала нажмите <b>«⚡ Быстрая задача»</b> в меню.",
            parse_mode=ParseMode.HTML,
        )
        return

    thinking_msg = await update.message.reply_text("🎙 Распознаю голосовое…")
    try:
        voice = update.message.voice
        file = await context.bot.get_file(voice.file_id)

        from ai_handler import transcribe_voice
        transcript = await transcribe_voice(file.file_path)

        chat_id = db.get_admin_active_chat(update.effective_user.id)
        # Шаг 1 визарда: подтверждение транскрипции
        context.user_data['ai_wizard'] = {
            'stage': 'transcript',
            'transcript': transcript,
            'chat_id': chat_id,
            'draft': None,
            'awaiting_field': None,
            'msg_id': thinking_msg.message_id,
        }
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Всё верно, продолжить", callback_data="ai_wiz|tr_ok")],
            [InlineKeyboardButton("🔁 Перезаписать голос",    callback_data="ai_wiz|tr_redo")],
            [InlineKeyboardButton("❌ Отмена",                 callback_data="ai_wiz|cancel")],
        ])
        await thinking_msg.edit_text(
            f"📝 <b>Распознано:</b>\n\n<i>{html.escape(transcript)}</i>\n\nВсё верно?",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
    except Exception as e:
        logger.error(f"[Voice] {e}")
        await thinking_msg.edit_text(f"⚠️ Ошибка: {e}")
        context.user_data.pop('ai_wizard', None)


# ─── AI визард: пошаговое подтверждение с поштучным редактированием ─────────

async def _ai_wiz_run_analyze(context: ContextTypes.DEFAULT_TYPE, msg, text: str, chat_id):
    """Запускает analyze_intent и переходит к review-шагу визарда."""
    from ai_handler import analyze_intent
    tz = get_chat_tz(chat_id) if chat_id else DEFAULT_TZ
    today_str = datetime.now(tz).strftime("%d.%m.%Y")
    try:
        intent_data = await analyze_intent(text, today_str)
    except Exception as e:
        await msg.edit_text(f"⚠️ Ошибка AI: {e}")
        context.user_data.pop('ai_wizard', None)
        return

    intent = intent_data.get('intent', 'unknown')
    if intent == 'unknown':
        reason = intent_data.get('reason', '')
        hint = (
            "🤖 Не понял запрос."
            + (f"\n\n<i>Причина:</i> {html.escape(str(reason))}" if reason else "")
            + "\n\nПримеры:\n"
            '• <i>"Поставь Башни завтра в 15:00"</i>\n'
            '• <i>"Добавь Золото каждую среду с 20:00 до 22:30"</i>\n'
            '• <i>"План на день: 1. Титаны 2. Стражи 3. Башни"</i>\n\n'
            "Нажмите <b>«⚡ Быстрая задача»</b> и попробуйте ещё раз."
        )
        await msg.edit_text(hint, parse_mode=ParseMode.HTML)
        context.user_data.pop('ai_wizard', None)
        context.user_data['ai_quick_mode'] = False
        return

    # Для задач нужен активный чат (кроме daily_plan, который тоже привязан к чату)
    if not chat_id:
        await msg.edit_text("⚠️ Сначала выберите группу в меню /start.")
        context.user_data.pop('ai_wizard', None)
        return

    # Нормализация и дефолты
    draft = {'intent': intent}
    if intent == 'add_event':
        draft['name']           = intent_data.get('name', 'Событие')
        draft['date']           = intent_data.get('date', '')
        draft['time']           = intent_data.get('time', '12:00')
        draft['notify_admins']  = intent_data.get('notify_admins', '30,15,5')
        draft['notify_players'] = intent_data.get('notify_players', '0')
    elif intent == 'add_cyclic':
        try:
            day = int(intent_data.get('day_of_week', 0))
        except (TypeError, ValueError):
            day = 0
        if day < 0 or day > 6:
            day = 0
        draft['name']           = intent_data.get('name', 'Задание')
        draft['day_of_week']    = day
        draft['start_time']     = intent_data.get('start_time', '12:00')
        draft['end_time']       = intent_data.get('end_time', '14:30')
        draft['notify_admins']  = intent_data.get('notify_admins', '30,15,5')
        draft['notify_players'] = intent_data.get('notify_players', '0')
    elif intent == 'daily_plan':
        draft['content']        = intent_data.get('content', '')
        draft['publish_time']   = intent_data.get('publish_time') or '08:00'

    wiz = context.user_data.get('ai_wizard') or {}
    wiz['stage'] = 'review'
    wiz['draft'] = draft
    wiz['chat_id'] = chat_id
    wiz['msg_id'] = msg.message_id
    context.user_data['ai_wizard'] = wiz

    await _ai_wiz_render_review(context, msg)


def _ai_wiz_render_review_text(draft: dict):
    """Строит текст и клавиатуру review-шага для draft."""
    intent = draft.get('intent')
    if intent == 'add_event':
        name = draft.get('name', '?')
        date_str = draft.get('date', '?')
        time_str = draft.get('time', '?')
        notify_a = draft.get('notify_admins', '30,15,5')
        notify_p = draft.get('notify_players', '0')
        lines = [
            "🧠 <b>Черновик разового события</b>",
            "",
            f"🔥 <b>Название:</b> {html.escape(str(name))}",
            f"📅 <b>Дата:</b> {html.escape(str(date_str)) if date_str else '<i>не указана</i>'}",
            f"⏰ <b>Время:</b> {html.escape(str(time_str))}",
            f"🔔 <b>Уведомления админам (мин):</b> <code>{html.escape(str(notify_a))}</code>",
            f"📣 <b>Уведомления игрокам (мин):</b> <code>{html.escape(str(notify_p))}</code>",
            "",
            "Проверьте каждое поле. Нажмите «✏️» для изменения.",
        ]
        kb = [
            [InlineKeyboardButton("✏️ Название",               callback_data="ai_wiz|edit|name")],
            [InlineKeyboardButton("✏️ Дата",                   callback_data="ai_wiz|edit|date")],
            [InlineKeyboardButton("✏️ Время",                  callback_data="ai_wiz|edit|time")],
            [InlineKeyboardButton("✏️ Уведомления админам",    callback_data="ai_wiz|edit|notify_admins")],
            [InlineKeyboardButton("✏️ Уведомления игрокам",    callback_data="ai_wiz|edit|notify_players")],
            [InlineKeyboardButton("✅ Сохранить",               callback_data="ai_wiz|save")],
            [InlineKeyboardButton("❌ Отмена",                  callback_data="ai_wiz|cancel")],
        ]
    elif intent == 'add_cyclic':
        name = draft.get('name', '?')
        day = int(draft.get('day_of_week', 0) or 0)
        if day < 0 or day > 6:
            day = 0
        day_name = DAY_NAMES_FULL[day]
        start_t = draft.get('start_time', '?')
        end_t = draft.get('end_time', '?')
        notify_a = draft.get('notify_admins', '30,15,5')
        notify_p = draft.get('notify_players', '0')
        lines = [
            "🧠 <b>Черновик регулярного задания</b>",
            "",
            f"⚔️ <b>Название:</b> {html.escape(str(name))}",
            f"📅 <b>День недели:</b> {day_name}",
            f"🟢 <b>Старт:</b> {html.escape(str(start_t))}",
            f"🔴 <b>Конец:</b> {html.escape(str(end_t))}",
            f"🔔 <b>Уведомления админам (мин):</b> <code>{html.escape(str(notify_a))}</code>",
            f"📣 <b>Уведомления игрокам (мин):</b> <code>{html.escape(str(notify_p))}</code>",
            "",
            "Проверьте каждое поле. Нажмите «✏️» для изменения.",
        ]
        kb = [
            [InlineKeyboardButton("✏️ Название",               callback_data="ai_wiz|edit|name")],
            [InlineKeyboardButton("✏️ День недели",            callback_data="ai_wiz|edit|day_of_week")],
            [InlineKeyboardButton("✏️ Время старта",           callback_data="ai_wiz|edit|start_time")],
            [InlineKeyboardButton("✏️ Время конца",            callback_data="ai_wiz|edit|end_time")],
            [InlineKeyboardButton("✏️ Уведомления админам",    callback_data="ai_wiz|edit|notify_admins")],
            [InlineKeyboardButton("✏️ Уведомления игрокам",    callback_data="ai_wiz|edit|notify_players")],
            [InlineKeyboardButton("✅ Сохранить",               callback_data="ai_wiz|save")],
            [InlineKeyboardButton("❌ Отмена",                  callback_data="ai_wiz|cancel")],
        ]
    elif intent == 'daily_plan':
        content = draft.get('content', '')
        publish_time = draft.get('publish_time', '08:00')
        preview = content[:400] + ("…" if len(content) > 400 else "")
        lines = [
            "📋 <b>Черновик плана на день</b>",
            "",
            f"⏰ <b>Время публикации:</b> {html.escape(str(publish_time))}",
            "",
            "<b>Текст плана:</b>",
            html.escape(preview) if preview else "<i>пусто</i>",
            "",
            "Проверьте поля. Нажмите «✏️» для изменения.",
        ]
        kb = [
            [InlineKeyboardButton("✏️ Время публикации",       callback_data="ai_wiz|edit|publish_time")],
            [InlineKeyboardButton("✏️ Текст плана",            callback_data="ai_wiz|edit|content")],
            [InlineKeyboardButton("✅ Сохранить",               callback_data="ai_wiz|save")],
            [InlineKeyboardButton("❌ Отмена",                  callback_data="ai_wiz|cancel")],
        ]
    else:
        lines = ["⚠️ Неизвестный тип задачи."]
        kb = [[InlineKeyboardButton("❌ Закрыть", callback_data="ai_wiz|cancel")]]
    return "\n".join(lines), InlineKeyboardMarkup(kb)


async def _ai_wiz_render_review(context: ContextTypes.DEFAULT_TYPE, msg):
    wiz = context.user_data.get('ai_wizard') or {}
    draft = wiz.get('draft') or {}
    text, markup = _ai_wiz_render_review_text(draft)
    try:
        await msg.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
    except Exception as e:
        logger.warning(f"[ai_wiz] edit failed: {e}")


def _ai_wiz_field_label(field: str) -> str:
    return {
        'name':           'название',
        'date':           'дата',
        'time':           'время',
        'day_of_week':    'день недели',
        'start_time':     'время старта',
        'end_time':       'время конца',
        'notify_admins':  'уведомления админам',
        'notify_players': 'уведомления игрокам',
        'content':        'текст плана',
        'publish_time':   'время публикации',
    }.get(field, field)


def _ai_wiz_field_hint(field: str) -> str:
    return {
        'date':           'Формат: <code>ДД.ММ.ГГГГ</code>. Пример: <code>25.12.2026</code>',
        'time':           'Формат: <code>ЧЧ:ММ</code>. Пример: <code>15:00</code>',
        'day_of_week':    'Число от 0 до 6: <code>0</code>=Пн, <code>1</code>=Вт, <code>2</code>=Ср, <code>3</code>=Чт, <code>4</code>=Пт, <code>5</code>=Сб, <code>6</code>=Вс',
        'start_time':     'Формат: <code>ЧЧ:ММ</code>. Пример: <code>20:00</code>',
        'end_time':       'Формат: <code>ЧЧ:ММ</code>. Пример: <code>22:30</code>',
        'notify_admins':  'Минуты до старта через запятую. Пример: <code>30,15,5</code>',
        'notify_players': 'Минуты до старта через запятую. <code>0</code> = в момент старта. Пример: <code>10,0</code>',
        'publish_time':   'Формат: <code>ЧЧ:ММ</code>. Пример: <code>08:00</code>',
        'name':           'Любой текст',
        'content':        'Любой текст плана (поддерживается HTML: &lt;b&gt;, &lt;i&gt;)',
    }.get(field, '')


def _ai_wiz_validate_field(field: str, raw: str):
    """Возвращает распарсенное значение или бросает ValueError."""
    raw = raw.strip()
    if field in ('name', 'content'):
        if not raw:
            raise ValueError("Пустое значение")
        return raw
    if field == 'date':
        dt = datetime.strptime(raw, "%d.%m.%Y")
        return dt.strftime("%d.%m.%Y")
    if field in ('time', 'start_time', 'end_time', 'publish_time'):
        dt = datetime.strptime(raw, "%H:%M")
        return dt.strftime("%H:%M")
    if field == 'day_of_week':
        v = int(raw)
        if v < 0 or v > 6:
            raise ValueError("Должно быть 0..6")
        return v
    if field in ('notify_admins', 'notify_players'):
        parts = [p.strip() for p in raw.split(',') if p.strip()]
        if not parts:
            raise ValueError("Пусто")
        nums = []
        for p in parts:
            n = int(p)
            if n < 0 or n > 1440:
                raise ValueError("Минуты: 0..1440")
            nums.append(n)
        return ",".join(str(n) for n in nums)
    return raw


async def _ai_wiz_handle_field_input(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> bool:
    """Обработка текстового ввода нового значения для поля визарда."""
    wiz = context.user_data.get('ai_wizard') or {}
    field = wiz.get('awaiting_field')
    if not field:
        return False
    try:
        value = _ai_wiz_validate_field(field, text)
    except Exception as e:
        await update.message.reply_text(
            f"⚠️ Неверный формат: {e}. Попробуйте ещё раз или нажмите «⬅️ Назад».",
            parse_mode=ParseMode.HTML,
        )
        return True

    draft = wiz.get('draft') or {}
    draft[field] = value
    wiz['draft'] = draft
    wiz['awaiting_field'] = None
    context.user_data['ai_wizard'] = wiz

    # Перерисовываем review в исходном сообщении
    msg_id = wiz.get('msg_id')
    chat_id = update.effective_chat.id
    review_text, markup = _ai_wiz_render_review_text(draft)
    if msg_id:
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id, message_id=msg_id,
                text=review_text, parse_mode=ParseMode.HTML, reply_markup=markup,
            )
            return True
        except Exception as e:
            logger.warning(f"[ai_wiz] re-render failed: {e}")
    # Fallback: новое сообщение
    new_msg = await update.message.reply_text(review_text, parse_mode=ParseMode.HTML, reply_markup=markup)
    wiz['msg_id'] = new_msg.message_id
    context.user_data['ai_wizard'] = wiz
    return True


async def _ai_wiz_save(context: ContextTypes.DEFAULT_TYPE, q) -> None:
    wiz = context.user_data.get('ai_wizard') or {}
    draft = wiz.get('draft') or {}
    intent = draft.get('intent')
    chat_id = wiz.get('chat_id')
    actor_id = q.from_user.id
    actor_name = q.from_user.full_name or q.from_user.username or f"ID:{actor_id}"

    if intent == 'add_event':
        name = draft.get('name', 'Событие')
        date_str = draft.get('date', '')
        time_str = draft.get('time', '12:00')
        notify_a = draft.get('notify_admins', '30,15,5')
        notify_p = draft.get('notify_players', '0')
        if not date_str:
            await q.edit_message_text("⚠️ Дата не указана. Нажмите «✏️ Дата» и введите вручную.")
            return
        chat_title = _get_chat_title_safe(chat_id)
        db.add_event_task(chat_id, name, date_str, time_str, notify_a, notify_p,
                          actor_user_id=actor_id, actor_name=actor_name)
        text = (
            f"✅ <b>Событие добавлено!</b>\n\n"
            f"👥 <b>Группа:</b> {html.escape(chat_title)}\n"
            f"🔥 <b>{html.escape(name)}</b>\n"
            f"📅 {html.escape(date_str)} в <code>{html.escape(time_str)}</code>\n"
            f"🔔 Уведомления админам (мин): <code>{html.escape(notify_a)}</code>\n"
            f"📣 Уведомления игрокам (мин): <code>{html.escape(notify_p)}</code>"
        )
    elif intent == 'add_cyclic':
        name = draft.get('name', 'Задание')
        try:
            day = int(draft.get('day_of_week', 0))
        except (TypeError, ValueError):
            day = 0
        if day < 0 or day > 6:
            day = 0
        start_t = draft.get('start_time', '12:00')
        end_t = draft.get('end_time', '14:30')
        notify_a = draft.get('notify_admins', '30,15,5')
        notify_p = draft.get('notify_players', '0')
        chat_title = _get_chat_title_safe(chat_id)
        db.add_cyclic_task(chat_id, day, name, start_t, end_t,
                           admin_notify=notify_a, player_notify=notify_p,
                           actor_user_id=actor_id, actor_name=actor_name)
        day_name = DAY_NAMES_SHORT[day]
        text = (
            f"✅ <b>Регулярное задание добавлено!</b>\n\n"
            f"👥 <b>Группа:</b> {html.escape(chat_title)}\n"
            f"⚔️ <b>{html.escape(name)}</b>\n"
            f"📅 Каждый <b>{day_name}</b>\n"
            f"⏰ <code>{html.escape(start_t)} – {html.escape(end_t)}</code>\n"
            f"🔔 Уведомления админам (мин): <code>{html.escape(notify_a)}</code>\n"
            f"📣 Уведомления игрокам (мин): <code>{html.escape(notify_p)}</code>"
        )
    elif intent == 'daily_plan':
        plan_text = draft.get('content', '') or wiz.get('transcript', '')
        publish_time = draft.get('publish_time', '08:00')
        context.user_data.pop('ai_wizard', None)
        context.user_data['ai_quick_mode'] = False
        # Передаём chat_id плана, чтобы downstream-логика использовала нужный чат
        context.user_data['plan_chat_id'] = chat_id
        await _save_plan_and_confirm(q, context, plan_text, publish_time)
        return
    else:
        await q.edit_message_text("⚠️ Неизвестный тип черновика.")
        context.user_data.pop('ai_wizard', None)
        return

    context.user_data.pop('ai_wizard', None)
    context.user_data['ai_quick_mode'] = False
    await q.edit_message_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📋 Список заданий", callback_data="menu|list_tasks")],
            [InlineKeyboardButton("🏠 Главное меню",   callback_data="menu|back")],
        ])
    )


def _get_chat_title_safe(chat_id) -> str:
    try:
        row = db.get_chat(chat_id) if chat_id else None
        if row and row.get('chat_title'):
            return str(row['chat_title'])
    except Exception:
        pass
    return str(chat_id) if chat_id else "—"


async def ai_wizard_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    parts = q.data.split("|")
    action = parts[1] if len(parts) > 1 else ""
    wiz = context.user_data.get('ai_wizard')

    if action == "cancel":
        context.user_data.pop('ai_wizard', None)
        context.user_data['ai_quick_mode'] = False
        await q.edit_message_text("❌ Отменено. Ничего не сохранено.")
        return

    if not wiz:
        await q.edit_message_text("⚠️ Черновик не найден. Нажмите «⚡ Быстрая задача» заново.")
        return

    if action == "tr_ok":
        # Подтверждение транскрипции → переход к анализу
        transcript = wiz.get('transcript', '')
        chat_id = wiz.get('chat_id')
        try:
            await q.edit_message_text("🤖 Анализирую запрос…")
        except Exception:
            pass
        await _ai_wiz_run_analyze(context, q.message, transcript, chat_id)
        return

    if action == "tr_redo":
        # Сбросить wizard, но оставить quick_mode включённым для новой попытки
        context.user_data.pop('ai_wizard', None)
        context.user_data['ai_quick_mode'] = True
        await q.edit_message_text("🎙 Надиктуйте задачу ещё раз.")
        return

    if action == "edit" and len(parts) >= 3:
        field = parts[2]
        wiz['awaiting_field'] = field
        context.user_data['ai_wizard'] = wiz
        label = _ai_wiz_field_label(field)
        hint = _ai_wiz_field_hint(field)
        await q.edit_message_text(
            f"✏️ <b>Введите новое значение для поля «{label}»:</b>\n\n{hint}",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⬅️ Назад к черновику", callback_data="ai_wiz|back_review")],
                [InlineKeyboardButton("❌ Отмена",             callback_data="ai_wiz|cancel")],
            ])
        )
        return

    if action == "back_review":
        wiz['awaiting_field'] = None
        context.user_data['ai_wizard'] = wiz
        await _ai_wiz_render_review(context, q.message)
        return

    if action == "save":
        await _ai_wiz_save(context, q)
        return


async def _process_plan_text(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    """Обрабатывает текст плана (введённый вручную или из голоса)."""
    context.user_data['plan_state'] = 'processing'

    if NVIDIA_API_KEY:
        thinking_msg = await update.message.reply_text("🤖 Оформляю план…")
        try:
            chat_id = context.user_data.get('plan_chat_id')
            chat_row = db.get_chat(chat_id) if chat_id else None
            chat_title = chat_row['chat_title'] if chat_row else "альянса"
            from ai_handler import generate_daily_plan
            plan_text = await generate_daily_plan(text, chat_title)
            await thinking_msg.delete()
        except Exception as e:
            plan_text = text
            await thinking_msg.edit_text(f"⚠️ AI недоступен, сохраняем как есть: {e}")
    else:
        plan_text = text

    await _save_plan_and_confirm(update, context, plan_text, "08:00")


# ─── Инициализация ────────────────────────────────────────────────────────────

async def post_init(application: Application):
    # Автоматически устанавливаем список команд для кнопки Menu (удаляя старые)
    from telegram import BotCommand
    commands = [
        BotCommand("start", "Главное меню (для админов)"),
        BotCommand("schedule", "Расписание на сегодня"),
        BotCommand("week", "Расписание на неделю"),
        BotCommand("notify_on", "Включить уведомления в ЛС"),
        BotCommand("notify_off", "Выключить уведомления в ЛС"),
        BotCommand("setchat", "Подключить группу к боту"),
        BotCommand("set_oe_topic", "Тема для ОЭ (внутри топика)"),
        BotCommand("set_event_topic", "Тема для событий (внутри топика)")
    ]
    await application.bot.set_my_commands(commands)
    logger.info("Команды бота успешно обновлены.")
    # Чистим транзиентные логи — AI-супервизор не должен по ним жаловаться.
    try:
        db.purge_forbidden_logs()
        db.purge_timeout_logs()
        logger.info("Старые логи блокировок и таймаутов очищены.")
    except Exception as e:
        logger.warning(f"purge logs failed: {e}")


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Необработанная ошибка: %s", context.error, exc_info=context.error)

# ─── Точка входа ─────────────────────────────────────────────────────────────

def main():
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_error_handler(on_error)
    
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("notify_on", cmd_notify_on))
    app.add_handler(CommandHandler("notify_off", cmd_notify_off))
    app.add_handler(CommandHandler("setchat", cmd_setchat))
    app.add_handler(CommandHandler("set_oe_topic", cmd_set_oe_topic))
    app.add_handler(CommandHandler("set_event_topic", cmd_set_event_topic))
    app.add_handler(CommandHandler("schedule", cmd_schedule))
    app.add_handler(CommandHandler("week", cmd_week))
    
    app.add_handler(CallbackQueryHandler(menu_callback, pattern=r"^menu\|"))
    app.add_handler(CallbackQueryHandler(setgroup_callback, pattern=r"^setgroup\|"))
    app.add_handler(CallbackQueryHandler(admin_confirm_callback, pattern=r"^admin_take\||^admin_done\||^admin_undo\||^admin_finish_event\|"))
    app.add_handler(CallbackQueryHandler(oe_manage_callback, pattern=r"^oemng\|(?!edit_tpl\|)"))
    app.add_handler(CallbackQueryHandler(daily_plan_callback, pattern=r"^plan\|"))
    app.add_handler(CallbackQueryHandler(ai_wizard_callback, pattern=r"^ai_wiz\|"))
    app.add_handler(CallbackQueryHandler(task_manager_callback, pattern=r"^taskmng\|"))
    app.add_handler(CallbackQueryHandler(instruction_callback, pattern=r"^instr\|"))
    # Кнопки постоянной клавиатуры (обрабатываются до ConvHandler, чтобы не пропустить)
    _kb_texts = [BTN_MENU, BTN_CHOOSE_GROUP, BTN_PLAN, BTN_TASKS, BTN_SCHEDULE, BTN_QUICK, BTN_MANAGE_OE, BTN_INSTRUCTION]
    import re as _re
    _kb_pattern = "^(" + "|".join(_re.escape(t) for t in _kb_texts) + ")$"
    app.add_handler(MessageHandler(
        filters.Regex(_kb_pattern) & filters.ChatType.PRIVATE,
        handle_reply_kb_buttons
    ))
    # Голосовые от администраторов в личке
    app.add_handler(MessageHandler(filters.VOICE & filters.ChatType.PRIVATE, handle_admin_voice))
    
    oe_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(oe_setup_start, pattern=r"^start_oe_setup$"),
            MessageHandler(filters.ChatType.PRIVATE & filters.Regex(f"^{_re.escape(BTN_SETUP_OE)}$"), oe_setup_start),
        ],
        states={
            OE_START_DATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, oe_setup_date)],
            OE_TZ: [MessageHandler(filters.TEXT & ~filters.COMMAND, oe_setup_tz)],
            OE_TIME1: [MessageHandler(filters.TEXT & ~filters.COMMAND, oe_setup_time1)],
            OE_SEQ1: [CallbackQueryHandler(oe_setup_seq1)],
            OE_TIME2: [MessageHandler(filters.TEXT & ~filters.COMMAND, oe_setup_time2)],
            OE_SEQ2: [CallbackQueryHandler(oe_setup_seq2)],
            OE_ADMIN_NOTIFY: [CallbackQueryHandler(oe_admin_notify)],
            OE_ADMIN_NOTIFY_CUSTOM: [MessageHandler(filters.TEXT & ~filters.COMMAND, oe_admin_notify_custom)],
            OE_PLAYER_NOTIFY: [CallbackQueryHandler(oe_player_notify)],
            OE_PLAYER_NOTIFY_CUSTOM: [MessageHandler(filters.TEXT & ~filters.COMMAND, oe_player_notify_custom)],
        },
        fallbacks=[CommandHandler("cancel", cancel), CommandHandler("start", cancel)]
    )
    app.add_handler(oe_conv)

    tpledit_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(oe_tpledit_start, pattern=r"^oemng\|edit_tpl\|[12]$")],
        states={
            TPLEDIT_TIME: [MessageHandler(filters.TEXT & ~filters.COMMAND, oe_tpledit_time)],
            TPLEDIT_SEQ: [CallbackQueryHandler(oe_tpledit_seq, pattern=r"^tpledit\|")],
        },
        fallbacks=[CommandHandler("cancel", cancel), CommandHandler("start", cancel)],
    )
    app.add_handler(tpledit_conv)
    
    ev_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(ev_start, pattern=r"^start_add_event$"),
            MessageHandler(filters.ChatType.PRIVATE & filters.Regex(f"^{_re.escape(BTN_ADD_EVENT)}$"), ev_start),
        ],
        states={
            EV_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, ev_name)],
            EV_DATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, ev_date)],
            EV_ADMIN_NOTIFY: [CallbackQueryHandler(ev_admin_notify)],
            EV_PLAYER_NOTIFY: [CallbackQueryHandler(ev_player_notify)],
            EV_PLAYER_NOTIFY_CUSTOM: [MessageHandler(filters.TEXT & ~filters.COMMAND, ev_player_notify_custom)],
        },
        fallbacks=[CommandHandler("cancel", cancel), CommandHandler("start", cancel)]
    )
    app.add_handler(ev_conv)

    cyc_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(cyc_start, pattern=r"^start_add_cyclic$"),
            MessageHandler(filters.ChatType.PRIVATE & filters.Regex(f"^{_re.escape(BTN_ADD_CYCLIC)}$"), cyc_start),
        ],
        states={
            CYC_DAY: [CallbackQueryHandler(cyc_day)],
            CYC_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, cyc_name)],
            CYC_START: [MessageHandler(filters.TEXT & ~filters.COMMAND, cyc_start_time)],
            CYC_END: [MessageHandler(filters.TEXT & ~filters.COMMAND, cyc_end_time)],
            CYC_ADMIN_NOTIFY: [CallbackQueryHandler(cyc_admin_notify)],
            CYC_PLAYER_NOTIFY: [CallbackQueryHandler(cyc_player_notify)],
            CYC_PLAYER_NOTIFY_CUSTOM: [MessageHandler(filters.TEXT & ~filters.COMMAND, cyc_player_notify_custom)],
        },
        fallbacks=[CommandHandler("cancel", cancel), CommandHandler("start", cancel)]
    )
    app.add_handler(cyc_conv)
    
    # Scheduler integration will go here
    from scheduler import TaskScheduler
    scheduler = TaskScheduler(app.bot)
    
    async def scheduler_job(context: ContextTypes.DEFAULT_TYPE):
        await scheduler._check_tasks()

    async def supervisor_job(context: ContextTypes.DEFAULT_TYPE):
        await scheduler.run_ai_supervisor()
        
    app.job_queue.run_repeating(scheduler_job, interval=30, first=5)
    app.job_queue.run_repeating(supervisor_job, interval=1800, first=60) # Каждые 30 мин
    
    # AI текстовый обработчик в группе 1 — ПОСЛЕ ConversationHandler'ов,
    # чтобы не перехватывать ввод диалогов (они в группе 0)
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE, handle_admin_text),
        group=1
    )

    app.run_polling()

if __name__ == "__main__":
    main()
