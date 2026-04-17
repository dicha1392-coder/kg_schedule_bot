import logging
import asyncio
import json
import os
from datetime import datetime, date, timedelta
from typing import Optional

import pytz
from telegram import Update, Bot, ChatMember, InlineKeyboardButton, InlineKeyboardMarkup, Chat
from telegram.constants import ParseMode, ChatMemberStatus
from telegram.ext import (
    Application, CommandHandler, ContextTypes,
    MessageHandler, CallbackQueryHandler, filters, ConversationHandler
)

from database import Database
from config import BOT_TOKEN, TIMEZONE, SUPERADMIN_IDS

# РљР»СЋС‡ NVIDIA NIM API (РґР»СЏ AI-С„СѓРЅРєС†РёР№)
NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY", "")

logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)

db = Database()
DEFAULT_TZ = pytz.timezone(TIMEZONE)

DAY_NAMES_SHORT = ['РџРЅ', 'Р’С‚', 'РЎСЂ', 'Р§С‚', 'РџС‚', 'РЎР±', 'Р’СЃ']
DAY_NAMES_FULL  = ['РџРѕРЅРµРґРµР»СЊРЅРёРє', 'Р’С‚РѕСЂРЅРёРє', 'РЎСЂРµРґР°', 'Р§РµС‚РІРµСЂРі', 'РџСЏС‚РЅРёС†Р°', 'РЎСѓР±Р±РѕС‚Р°', 'Р’РѕСЃРєСЂРµСЃРµРЅСЊРµ']

# РЎРѕСЃС‚РѕСЏРЅРёСЏ РґР»СЏ СЂР°Р·РѕРІС‹С… СЃРѕР±С‹С‚РёР№
(EV_GROUP, EV_NAME, EV_DATE, EV_TIME, EV_ADMIN_NOTIFY, EV_PLAYER_NOTIFY, EV_CONFIRM) = range(10, 17)

# РЎРѕСЃС‚РѕСЏРЅРёСЏ РґР»СЏ С†РёРєР»РёС‡РЅС‹С… СЃРѕР±С‹С‚РёР№
(CYC_GROUP, CYC_DAY, CYC_NAME, CYC_START, CYC_END, CYC_CONFIRM) = range(20, 26)

# в”Ђв”Ђв”Ђ РџСЂР°РІР° Рё РЈС‚РёР»РёС‚С‹ в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ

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

# в”Ђв”Ђв”Ђ Р“Р»Р°РІРЅРѕРµ РјРµРЅСЋ в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type in (Chat.GROUP, Chat.SUPERGROUP):
        await update.message.reply_text(
            "рџЋ® <b>Р‘РѕС‚ СЂР°СЃРїРёСЃР°РЅРёСЏ Р·Р°РїСѓС‰РµРЅ!</b>\n\n"
            "рџ“… /schedule вЂ” СЂР°СЃРїРёСЃР°РЅРёРµ РЅР° СЃРµРіРѕРґРЅСЏ\n"
            "рџ“† /week вЂ” СЂР°СЃРїРёСЃР°РЅРёРµ РЅР° РЅРµРґРµР»СЋ\n",
            parse_mode=ParseMode.HTML
        )
        return

    admin = await is_admin(update, context)
    if admin:
        await send_admin_menu(update, context)
    else:
        await update.message.reply_text(
            "рџ‘‹ РџСЂРёРІРµС‚! РЇ вЂ” Р±РѕС‚ СЂР°СЃРїРёСЃР°РЅРёСЏ. Р§С‚РѕР±С‹ РїРѕР»СѓС‡РёС‚СЊ РїСЂР°РІР° Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂР°, "
            "РґРѕР±Р°РІСЊ РјРµРЅСЏ РІ РіСЂСѓРїРїСѓ, РґР°Р№ РїСЂР°РІР° Рё РЅР°РїРёС€Рё С‚Р°Рј <code>/setchat</code>.",
            parse_mode=ParseMode.HTML
        )

async def send_admin_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    active_chat_id = db.get_admin_active_chat(uid)
    active_label = "РќРµ РІС‹Р±СЂР°РЅР°"
    if active_chat_id:
        c = db.get_chat(active_chat_id)
        if c: active_label = c['chat_title']

    ai_badge = " рџ¤–" if NVIDIA_API_KEY else ""
    kb = [
        [InlineKeyboardButton("рџ”„ Р’С‹Р±СЂР°С‚СЊ РіСЂСѓРїРїСѓ", callback_data="menu|choose_group")],
        [InlineKeyboardButton("вљ”пёЏ Р”РѕР±Р°РІРёС‚СЊ СЂРµРіСѓР»СЏСЂРЅРѕРµ Р·Р°РґР°РЅРёРµ", callback_data="start_add_cyclic")],
        [InlineKeyboardButton("рџ”Ґ Р”РѕР±Р°РІРёС‚СЊ СЂР°Р·РѕРІРѕРµ СЃРѕР±С‹С‚РёРµ", callback_data="start_add_event")],
        [InlineKeyboardButton("рџ›Ў РќР°СЃС‚СЂРѕРёС‚СЊ РћРіРЅРµРЅРЅСѓСЋ Р­РєСЃРїРµРґРёС†РёСЋ (РћР­)", callback_data="start_oe_setup")],
        [InlineKeyboardButton("вљ™пёЏ РЈРїСЂР°РІР»РµРЅРёРµ РћР­ (Р Р°СЃРїРёСЃР°РЅРёРµ/РџР°СѓР·Р°)", callback_data="menu|oe_manage")],
        [InlineKeyboardButton(f"рџ“… РџР»Р°РЅ РЅР° РґРµРЅСЊ{ai_badge}", callback_data="menu|daily_plan")],
        [InlineKeyboardButton("рџ“‹ РЎРїРёСЃРѕРє РІСЃРµС… Р·Р°РґР°РЅРёР№", callback_data="menu|list_tasks")],
        [InlineKeyboardButton("рџ“– РРЅСЃС‚СЂСѓРєС†РёСЏ РїРѕ РЅР°СЃС‚СЂРѕР№РєРµ", callback_data="menu|instruction")],
    ]
    text = (
        f"рџЋ® <b>Р“Р»Р°РІРЅРѕРµ РјРµРЅСЋ Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂР°</b>\n\n"
        f"рџ“Њ РўРµРєСѓС‰Р°СЏ РіСЂСѓРїРїР°: <b>{active_label}</b>\n\n"
        f"Р’С‹Р±РµСЂРёС‚Рµ РґРµР№СЃС‚РІРёРµ:"
    )
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    else:
        await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)

async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    action = q.data.split("|")[1]

    if action == "back":
        await send_admin_menu(update, context)
    elif action == "choose_group":
        chats = await _get_manageable_chats(context.bot, q.from_user.id)
        kb = [[InlineKeyboardButton(f"рџ“Њ {c['chat_title']}", callback_data=f"setgroup|{c['chat_id']}")] for c in chats]
        kb.append([InlineKeyboardButton("рџ”™ РќР°Р·Р°Рґ", callback_data="menu|back")])
        await q.edit_message_text("рџ“Њ <b>Р’С‹Р±РµСЂРёС‚Рµ РіСЂСѓРїРїСѓ:</b>", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    elif action == "list_tasks":
        await _show_list_tasks(update, context)
    elif action == "oe_manage":
        await _show_oe_manage(update, context)
    elif action == "daily_plan":
        await _show_daily_plan_menu(update, context)
    elif action == "instruction":
        await _show_instruction(update, context)

async def _show_instruction(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    
    text = (
        "рџ“– <b>РџРћР”Р РћР‘РќРђРЇ РРќРЎРўР РЈРљР¦РРЇ РџРћ РќРђРЎРўР РћР™РљР• Р‘РћРўРђ</b>\n\n"
        "<b>РЁР°Рі 1: Р”РѕР±Р°РІР»РµРЅРёРµ РІ РіСЂСѓРїРїСѓ</b>\n"
        "1. Р”РѕР±Р°РІСЊС‚Рµ Р±РѕС‚Р° РІ РІР°С€Сѓ РіСЂСѓРїРїСѓ/С‡Р°С‚ Telegram.\n"
        "2. Р’С‹РґР°Р№С‚Рµ РµРјСѓ РїСЂР°РІР° Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂР° (РѕРЅ РґРѕР»Р¶РµРЅ РёРјРµС‚СЊ РїСЂР°РІР° РїРёСЃР°С‚СЊ СЃРѕРѕР±С‰РµРЅРёСЏ).\n"
        "3. РџСЂСЏРјРѕ РІ РіСЂСѓРїРїРµ РЅР°РїРёС€РёС‚Рµ РєРѕРјР°РЅРґСѓ: <code>/setchat</code>\n"
        "<i>(Р‘РѕС‚ РѕС‚РІРµС‚РёС‚, С‡С‚Рѕ РіСЂСѓРїРїР° СѓСЃРїРµС€РЅРѕ РїРѕРґРєР»СЋС‡РµРЅР°, Рё РІС‹ СЃС‚Р°РЅРµС‚Рµ РµС‘ Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂРѕРј РІ Р±РѕС‚Рµ).</i>\n\n"
        "<b>РЁР°Рі 2 (РћРїС†РёРѕРЅР°Р»СЊРЅРѕ): РќР°СЃС‚СЂРѕР№РєР° РўРµРј (РўРѕРїРёРєРѕРІ)</b>\n"
        "Р•СЃР»Рё РІР°С€Р° РіСЂСѓРїРїР° СЂР°Р·РґРµР»РµРЅР° РЅР° РўРµРјС‹ (Forums), РІС‹ РјРѕР¶РµС‚Рµ СЃРґРµР»Р°С‚СЊ С‚Р°Рє, С‡С‚РѕР±С‹ Р±РѕС‚ РїРёСЃР°Р» СЂР°Р·РЅС‹Рµ СѓРІРµРґРѕРјР»РµРЅРёСЏ РІ СЂР°Р·РЅС‹Рµ С‚РµРјС‹:\n"
        "1. Р—Р°Р№РґРёС‚Рµ РІ С‚РµРјСѓ, РєСѓРґР° Р±РѕС‚ РґРѕР»Р¶РµРЅ РїСЂРёСЃС‹Р»Р°С‚СЊ <b>РћРіРЅРµРЅРЅСѓСЋ Р­РєСЃРїРµРґРёС†РёСЋ</b> Рё РЅР°РїРёС€РёС‚Рµ РєРѕРјР°РЅРґСѓ: <code>/set_oe_topic</code>\n"
        "2. Р—Р°Р№РґРёС‚Рµ РІ С‚РµРјСѓ РґР»СЏ <b>Р Р°Р·РѕРІС‹С… СЃРѕР±С‹С‚РёР№</b> Рё РЅР°РїРёС€РёС‚Рµ РєРѕРјР°РЅРґСѓ: <code>/set_event_topic</code>\n\n"
        "<b>РЁР°Рі 3: РќР°СЃС‚СЂРѕР№РєР° Р·Р°РґР°РЅРёР№ (Р·РґРµСЃСЊ, РІ Р»РёС‡РЅС‹С… СЃРѕРѕР±С‰РµРЅРёСЏС…)</b>\n"
        "1. РќР°Р¶РјРёС‚Рµ <b>В«рџ”„ Р’С‹Р±СЂР°С‚СЊ РіСЂСѓРїРїСѓВ»</b> Рё РІС‹Р±РµСЂРёС‚Рµ РІР°С€Сѓ РіСЂСѓРїРїСѓ.\n"
        "2. РќР°Р¶РјРёС‚Рµ <b>В«рџ›Ў РќР°СЃС‚СЂРѕРёС‚СЊ РћРіРЅРµРЅРЅСѓСЋ Р­РєСЃРїРµРґРёС†РёСЋ (РћР­)В»</b> Рё РІРІРµРґРёС‚Рµ РґР°С‚Сѓ РЅР°С‡Р°Р»Р° (РїРѕРЅРµРґРµР»СЊРЅРёРє). Р‘РѕС‚ СЃР°Рј СЂР°СЃРїРёС€РµС‚ 21 РґРµРЅСЊ.\n"
        "3. РР»Рё РЅР°Р¶РёРјР°Р№С‚Рµ <b>В«рџ”Ґ Р”РѕР±Р°РІРёС‚СЊ СЂР°Р·РѕРІРѕРµ СЃРѕР±С‹С‚РёРµВ»</b>, С‡С‚РѕР±С‹ РїРѕСЃС‚Р°РІРёС‚СЊ СЂР°Р·РѕРІС‹Рµ СЌРІРµРЅС‚С‹.\n\n"
        "рџ’Ў <b>РљР°Рє СЂР°Р±РѕС‚Р°СЋС‚ СѓРІРµРґРѕРјР»РµРЅРёСЏ:</b>\n"
        "Р—Р° 30, 15 Рё 5 РјРёРЅСѓС‚ РґРѕ С‚РѕРіРѕ, РєР°Рє РЅСѓР¶РЅРѕ <b>РїРѕСЃС‚Р°РІРёС‚СЊ Р·Р°РґР°РЅРёРµ РІ РёРіСЂРµ</b>, Р±РѕС‚ РїСЂРёС€Р»РµС‚ РІР°Рј (Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂР°Рј) СЃРѕРѕР±С‰РµРЅРёРµ СЃСЋРґР°, РІ Р»РёС‡РєСѓ. Р’С‹ РЅР°Р¶РёРјР°РµС‚Рµ В«РЇ РїРѕСЃС‚Р°РІРёР»(Р°)В», Рё Р±РѕС‚ СЃР°Рј РєСЂР°СЃРёРІРѕ РѕРїРѕРІРµС‰Р°РµС‚ РІСЃРµС… РёРіСЂРѕРєРѕРІ РІ РіСЂСѓРїРїРµ!"
    )
    kb = [[InlineKeyboardButton("рџ”™ РќР°Р·Р°Рґ", callback_data="menu|back")]]
    await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)

async def setgroup_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    chat_id = int(q.data.split("|")[1])
    db.set_admin_active_chat(q.from_user.id, chat_id)
    await send_admin_menu(update, context)

# в”Ђв”Ђв”Ђ Р СѓС‡РЅС‹Рµ РїРѕРґС‚РІРµСЂР¶РґРµРЅРёСЏ Р°РґРјРёРЅР°РјРё в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ

async def admin_confirm_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    parts = q.data.split("|")
    action = parts[0]
    conf_id = int(parts[1])

    conf = db.get_confirmation(conf_id)
    if not conf:
        await q.edit_message_text("вќЊ Р—Р°РґР°РЅРёРµ СѓР¶Рµ СѓРґР°Р»РµРЅРѕ РёР»Рё РЅРµ Р°РєС‚СѓР°Р»СЊРЅРѕ.")
        return

    chat_id = conf['chat_id']
    chat = db.get_chat(chat_id)
    title = chat['chat_title'] if chat else "Р“СЂСѓРїРїР°"

    # РРјСЏ С‚РµРєСѓС‰РµРіРѕ Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂР°
    admin_user = q.from_user
    admin_name = admin_user.full_name or admin_user.username or f"ID:{admin_user.id}"
    admin_mention = f"<a href='tg://user?id={admin_user.id}'>{admin_name}</a>"

    # Р”РµС‚Р°Р»Рё Р·Р°РґР°РЅРёСЏ
    task_name = "РќРµРёР·РІРµСЃС‚РЅРѕРµ Р·Р°РґР°РЅРёРµ"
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
            # РџРѕРєР°Р·С‹РІР°РµРј РєС‚Рѕ СѓР¶Рµ РІР·СЏР»
            taken_name = conf.get('taken_by_name') or "Р”СЂСѓРіРѕР№ Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂ"
            await q.edit_message_text(
                f"вљ пёЏ Р—Р°РґР°РЅРёРµ СѓР¶Рµ РІР·СЏР» РІ СЂР°Р±РѕС‚Сѓ: <b>{taken_name}</b>",
                parse_mode=ParseMode.HTML
            )
            return

        db.update_confirmation_status(conf_id, 'taken', admin_user.id, admin_name)

        # РЈРІРµРґРѕРјР»СЏРµРј РґСЂСѓРіРёС… Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂРѕРІ С‡С‚Рѕ РєС‚Рѕ-С‚Рѕ РІР·СЏР» Р·Р°РґР°РЅРёРµ
        admins = db.get_all_group_admins()
        for adm in admins:
            if adm['user_id'] != admin_user.id and db.get_admin_active_chat(adm['user_id']) == chat_id:
                try:
                    await context.bot.send_message(
                        chat_id=adm['user_id'],
                        text=f"рџ‘¤ {admin_mention} РІР·СЏР»(Р°) РІ СЂР°Р±РѕС‚Сѓ Р·Р°РґР°РЅРёРµ <b>{task_name}</b>.",
                        parse_mode=ParseMode.HTML
                    )
                except Exception:
                    pass

        kb = [[InlineKeyboardButton("вњ… РЇ РїРѕСЃС‚Р°РІРёР»(Р°) Р·Р°РґР°РЅРёРµ", callback_data=f"admin_done|{conf_id}")]]
        await q.edit_message_text(
            f"вњ‹ Р’С‹ РІР·СЏР»Рё Р·Р°РґР°РЅРёРµ РІ СЂР°Р±РѕС‚Сѓ:\n"
            f"вљ”пёЏ <b>{task_name}</b>\n"
            f"рџ“Њ Р“СЂСѓРїРїР°: {title}\n\n"
            f"Р—Р°Р№РґРёС‚Рµ РІ РёРіСЂСѓ Рё РїРѕСЃС‚Р°РІСЊС‚Рµ Р·Р°РґР°РЅРёРµ. Р—Р°С‚РµРј РЅР°Р¶РјРёС‚Рµ РєРЅРѕРїРєСѓ РЅРёР¶Рµ.",
            reply_markup=InlineKeyboardMarkup(kb),
            parse_mode=ParseMode.HTML
        )

    elif action == "admin_done":
        if conf['status'] == 'completed':
            done_name = conf.get('done_by_name') or "РђРґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂ"
            await q.edit_message_text(
                f"вњ… Р—Р°РґР°РЅРёРµ СѓР¶Рµ РїРѕРґС‚РІРµСЂР¶РґРµРЅРѕ Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂРѕРј <b>{done_name}</b>.",
                parse_mode=ParseMode.HTML
            )
            return

        db.update_confirmation_status(conf_id, 'completed', admin_user.id, admin_name)

        if task_type == 'oe':
            db.update_oe_task_status(conf['task_id'], 'active')

        await q.edit_message_text(
            f"вњ… РћС‚Р»РёС‡РЅРѕ, <b>{admin_name}</b>! Р’С‹ РїРѕРґС‚РІРµСЂРґРёР»Рё СЃС‚Р°СЂС‚ Р·Р°РґР°РЅРёСЏ <b>{task_name}</b>.",
            parse_mode=ParseMode.HTML
        )

        # РћРїСЂРµРґРµР»СЏРµРј РЅСѓР¶РЅС‹Р№ С‚РѕРїРёРє
        thread_id = None
        if chat:
            thread_id = chat.get('cyclic_thread_id') if task_type in ('cyclic', 'oe') else chat.get('event_thread_id')

        # РџСѓР±Р»РёС‡РЅРѕРµ СѓРІРµРґРѕРјР»РµРЅРёРµ РІ РіСЂСѓРїРїСѓ вЂ” СЃ РёРјРµРЅРµРј Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂР°
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text=(
                    f"рџЋ® <b>Р—РђР”РђРќРР• РќРђР§РђР›РћРЎР¬!</b>\n\n"
                    f"вљ”пёЏ <b>{task_name}</b>\n\n"
                    f"вњ… РџРѕСЃС‚Р°РІРёР»(Р°): {admin_mention}"
                ),
                parse_mode=ParseMode.HTML,
                message_thread_id=thread_id
            )
        except Exception as e:
            logger.error(f"РќРµ СѓРґР°Р»РѕСЃСЊ РѕС‚РїСЂР°РІРёС‚СЊ СЃРѕРѕР±С‰РµРЅРёРµ РІ РіСЂСѓРїРїСѓ {chat_id}: {e}")
            await q.message.reply_text(
                f"вљ пёЏ Р—Р°РґР°РЅРёРµ РѕС‚РјРµС‡РµРЅРѕ, РЅРѕ СѓРІРµРґРѕРјР»РµРЅРёРµ РІ РіСЂСѓРїРїСѓ РЅРµ РѕС‚РїСЂР°РІР»РµРЅРѕ.\n"
                f"РћС€РёР±РєР°: {e}\n\n"
                f"РЈР±РµРґРёС‚РµСЃСЊ С‡С‚Рѕ Р±РѕС‚ вЂ” Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂ РіСЂСѓРїРїС‹!"
            )

    elif action == "admin_finish_event":
        task_id = conf['task_id']
        t = db.get_event_task_by_id(task_id)
        if t:
            db.delete_event_task(task_id)
            await q.edit_message_text(
                f"вњ… Р Р°Р·РѕРІРѕРµ СЃРѕР±С‹С‚РёРµ <b>{t['name']}</b> Р·Р°РІРµСЂС€РµРЅРѕ Рё СѓРґР°Р»РµРЅРѕ РёР· СЂР°СЃРїРёСЃР°РЅРёСЏ.",
                parse_mode=ParseMode.HTML
            )
        else:
            await q.edit_message_text("вќЊ РЎРѕР±С‹С‚РёРµ СѓР¶Рµ Р±С‹Р»Рѕ СѓРґР°Р»РµРЅРѕ.")


# в”Ђв”Ђв”Ђ Р Р°СЃРїРёСЃР°РЅРёРµ (РџСЂРѕСЃРјРѕС‚СЂ) в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ

async def _show_list_tasks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = db.get_admin_active_chat(update.effective_user.id)
    if not chat_id: return
    
    cyclic = db.get_all_cyclic_tasks(chat_id)
    events = db.get_all_event_tasks(chat_id)
    
    text = "рџ“„ <b>РЎРїРёСЃРѕРє РІСЃРµС… Р·Р°РґР°РЅРёР№</b>\nв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓ\n\n"
    
    if cyclic:
        text += "рџ”„ <b>Р РµРіСѓР»СЏСЂРЅС‹Рµ:</b>\n"
        for t in cyclic:
            text += f" вЂў <code>[ID:{t['id']}]</code> {DAY_NAMES_SHORT[t['day_of_week']]} {t['start_time']}-{t['end_time']} : {t['name']}\n"
        text += "\n"
        
    if events:
        text += "рџ”Ґ <b>Р Р°Р·РѕРІС‹Рµ СЃРѕР±С‹С‚РёСЏ:</b>\n"
        for t in events:
            text += f" вЂў <code>[ID:{t['id']}]</code> {t['event_date']} {t['event_time']} : {t['name']}\n"
            
    if not cyclic and not events:
        text += "рџ“­ РћР±С‹С‡РЅС‹С… СЂРµРіСѓР»СЏСЂРЅС‹С… Рё СЂР°Р·РѕРІС‹С… Р·Р°РґР°РЅРёР№ РЅРµС‚.\n\n"
        
    text += "рџ›Ў <b>РћРіРЅРµРЅРЅР°СЏ Р­РєСЃРїРµРґРёС†РёСЏ (РћР­):</b>\nР§С‚РѕР±С‹ РїРѕСЃРјРѕС‚СЂРµС‚СЊ СЂР°СЃРїРёСЃР°РЅРёРµ РћР­ РЅР° СЃРµРіРѕРґРЅСЏ РёР»Рё СѓРїСЂР°РІР»СЏС‚СЊ РёРј, РІРµСЂРЅРёС‚РµСЃСЊ РІ РіР»Р°РІРЅРѕРµ РјРµРЅСЋ Рё РЅР°Р¶РјРёС‚Рµ <b>В«вљ™пёЏ РЈРїСЂР°РІР»РµРЅРёРµ РћР­В»</b>."
        
    kb = [[InlineKeyboardButton("рџ”™ РќР°Р·Р°Рґ", callback_data="menu|back")]]
    await update.callback_query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)

# Р‘Р°Р·РѕРІС‹Рµ РєРѕРјР°РЅРґС‹ РіСЂСѓРїРїС‹
async def cmd_setchat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type not in (Chat.GROUP, Chat.SUPERGROUP): return
    db.register_chat(chat.id, chat.title or "Р“СЂСѓРїРїР°")
    db.register_group_admin(update.effective_user.id, update.effective_user.username, update.effective_user.full_name)
    await update.message.reply_text("вњ… Р“СЂСѓРїРїР° РїРѕРґРєР»СЋС‡РµРЅР° Рє Р±РѕС‚Сѓ!")

async def cmd_set_oe_topic(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type not in (Chat.GROUP, Chat.SUPERGROUP): return
    if not update.effective_message.message_thread_id:
        await update.message.reply_text("Р­С‚Сѓ РєРѕРјР°РЅРґСѓ РЅСѓР¶РЅРѕ РїРёСЃР°С‚СЊ РІРЅСѓС‚СЂРё С‚РѕРїРёРєР° (С‚РµРјС‹)!")
        return
    db.set_chat_topic(chat.id, 'cyclic', update.effective_message.message_thread_id)
    await update.message.reply_text("вњ… Р­С‚Р° С‚РµРјР° СѓСЃС‚Р°РЅРѕРІР»РµРЅР° РґР»СЏ СѓРІРµРґРѕРјР»РµРЅРёР№ РћР­ / Р¦РёРєР»РёС‡РЅС‹С… Р·Р°РґР°РЅРёР№!")

async def cmd_set_event_topic(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type not in (Chat.GROUP, Chat.SUPERGROUP): return
    if not update.effective_message.message_thread_id:
        await update.message.reply_text("Р­С‚Сѓ РєРѕРјР°РЅРґСѓ РЅСѓР¶РЅРѕ РїРёСЃР°С‚СЊ РІРЅСѓС‚СЂРё С‚РѕРїРёРєР° (С‚РµРјС‹)!")
        return
    db.set_chat_topic(chat.id, 'event', update.effective_message.message_thread_id)
    await update.message.reply_text("вњ… Р­С‚Р° С‚РµРјР° СѓСЃС‚Р°РЅРѕРІР»РµРЅР° РґР»СЏ СЂР°Р·РѕРІС‹С… СЃРѕР±С‹С‚РёР№!")

async def cmd_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    chat_id = chat.id if chat.type in (Chat.GROUP, Chat.SUPERGROUP) else db.get_admin_active_chat(update.effective_user.id)
    if not chat_id: return
    
    tz = get_chat_tz(chat_id)
    now = datetime.now(tz)
    date_str = now.strftime("%d.%m.%Y")
    
    cyclic = db.get_cyclic_tasks_for_day(chat_id, now.weekday())
    events = db.get_event_tasks_for_date(chat_id, date_str)
    
    text = f"рџ“… <b>Р Р°СЃРїРёСЃР°РЅРёРµ РЅР° СЃРµРіРѕРґРЅСЏ</b> ({date_str})\nв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓ\n\n"
    for t in cyclic:
        text += f"рџ”„ <code>{t['start_time']} - {t['end_time']}</code> вљ”пёЏ {t['name']}\n"
    for t in events:
        text += f"рџ”Ґ <code>{t['event_time']}</code> вљ”пёЏ {t['name']}\n"
        
    if not cyclic and not events: text += "рџґ Р—Р°РґР°РЅРёР№ РЅРµС‚."
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)

async def cmd_week(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    chat_id = chat.id if chat.type in (Chat.GROUP, Chat.SUPERGROUP) else db.get_admin_active_chat(update.effective_user.id)
    if not chat_id: return
    
    text = "рџ“† <b>Р Р°СЃРїРёСЃР°РЅРёРµ РЅР° РЅРµРґРµР»СЋ</b>\nв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓв”Ѓ\n"
    for day in range(7):
        tasks = db.get_cyclic_tasks_for_day(chat_id, day)
        if tasks:
            text += f"\nрџ“Њ <b>{DAY_NAMES_FULL[day]}</b>\n"
            for t in tasks: text += f" <code>{t['start_time']}-{t['end_time']}</code> вљ”пёЏ {t['name']}\n"
            
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)

# в”Ђв”Ђв”Ђ Р”РѕР±Р°РІР»РµРЅРёРµ Р Р°Р·РѕРІРѕРіРѕ РЎРѕР±С‹С‚РёСЏ (WIZARD) в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ

async def ev_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    
    chat_id = db.get_admin_active_chat(q.from_user.id)
    if not chat_id: return ConversationHandler.END
    context.user_data['ev_chat_id'] = chat_id
    
    await q.edit_message_text(
        "рџ”Ґ <b>РЎРѕР·РґР°РЅРёРµ СЂР°Р·РѕРІРѕРіРѕ СЃРѕР±С‹С‚РёСЏ</b>\n\n"
        "РЁР°Рі 1: РќР°РїРёС€РёС‚Рµ С‚РµРєСЃС‚РѕРј <b>РЅР°Р·РІР°РЅРёРµ СЃРѕР±С‹С‚РёСЏ</b> (РЅР°РїСЂРёРјРµСЂ: <i>РќР°С€РµСЃС‚РІРёРµ РґСѓС…РѕРІ</i>):",
        parse_mode=ParseMode.HTML
    )
    return EV_NAME

async def ev_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['ev_name'] = update.message.text
    await update.message.reply_text(
        "РЁР°Рі 2: РќР°РїРёС€РёС‚Рµ <b>РґР°С‚Сѓ Рё РІСЂРµРјСЏ</b> СЃРѕР±С‹С‚РёСЏ РІ С„РѕСЂРјР°С‚Рµ <code>Р”Р”.РњРњ Р§Р§:РњРњ</code> (РЅР°РїСЂРёРјРµСЂ: <code>25.04 19:30</code>):",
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
        await update.message.reply_text("вќЊ РћС€РёР±РєР° С„РѕСЂРјР°С‚Р°. РџРѕР¶Р°Р»СѓР№СЃС‚Р°, РёСЃРїРѕР»СЊР·СѓР№С‚Рµ С„РѕСЂРјР°С‚ <code>Р”Р”.РњРњ Р§Р§:РњРњ</code> (РЅР°РїСЂРёРјРµСЂ: <code>25.04 19:30</code>):", parse_mode=ParseMode.HTML)
        return EV_DATE

    kb = [
        [InlineKeyboardButton("Р—Р° 30, 15 Рё 5 РјРёРЅСѓС‚", callback_data="30,15,5")],
        [InlineKeyboardButton("РўРѕР»СЊРєРѕ Р·Р° 5 РјРёРЅСѓС‚", callback_data="5")],
        [InlineKeyboardButton("Р‘РµР· СѓРІРµРґРѕРјР»РµРЅРёР№ Р°РґРјРёРЅР°Рј", callback_data="0")]
    ]
    await update.message.reply_text(
        "РЁР°Рі 3: Р’С‹Р±РµСЂРёС‚Рµ <b>РІСЂРµРјСЏ СѓРІРµРґРѕРјР»РµРЅРёР№ РґР»СЏ Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂРѕРІ</b> (РґРѕ СЃС‚Р°СЂС‚Р°):",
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
        [InlineKeyboardButton("РўРѕР»СЊРєРѕ РІ РјРѕРјРµРЅС‚ СЃС‚Р°СЂС‚Р°", callback_data="0")],
        [InlineKeyboardButton("Р—Р° 15 РјРёРЅ Рё РІ РјРѕРјРµРЅС‚ СЃС‚Р°СЂС‚Р°", callback_data="15,0")]
    ]
    await q.edit_message_text(
        "РЁР°Рі 4: Р’С‹Р±РµСЂРёС‚Рµ <b>РІСЂРµРјСЏ СѓРІРµРґРѕРјР»РµРЅРёР№ РґР»СЏ РёРіСЂРѕРєРѕРІ</b> (РїСѓР±Р»РёС‡РЅРѕ РІ РіСЂСѓРїРїСѓ):",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.HTML
    )
    return EV_PLAYER_NOTIFY

async def ev_player_notify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data.startswith(("menu|", "start_")): return ConversationHandler.END
    context.user_data['ev_player_notif'] = q.data
    
    ud = context.user_data
    db.add_event_task(
        ud['ev_chat_id'], ud['ev_name'], ud['ev_date_str'], ud['ev_time_str'],
        ud['ev_admin_notif'], ud['ev_player_notif']
    )
    
    kb = [[InlineKeyboardButton("Р’РµСЂРЅСѓС‚СЊСЃСЏ РІ РјРµРЅСЋ", callback_data="menu|back")]]
    await q.edit_message_text("вњ… Р Р°Р·РѕРІРѕРµ СЃРѕР±С‹С‚РёРµ СѓСЃРїРµС€РЅРѕ РґРѕР±Р°РІР»РµРЅРѕ!", reply_markup=InlineKeyboardMarkup(kb))
    return ConversationHandler.END

# в”Ђв”Ђв”Ђ Р”РѕР±Р°РІР»РµРЅРёРµ Р¦РёРєР»РёС‡РЅРѕРіРѕ РЎРѕР±С‹С‚РёСЏ (WIZARD) в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ

async def cyc_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    chat_id = db.get_admin_active_chat(q.from_user.id)
    if not chat_id: return ConversationHandler.END
    context.user_data['cyc_chat_id'] = chat_id
    
    kb = []
    row = []
    for i, d in enumerate(DAY_NAMES_SHORT):
        row.append(InlineKeyboardButton(d, callback_data=str(i)))
        if len(row) == 4:
            kb.append(row)
            row = []
    if row: kb.append(row)
    
    await q.edit_message_text(
        "рџ”„ <b>РЎРѕР·РґР°РЅРёРµ СЂРµРіСѓР»СЏСЂРЅРѕРіРѕ Р·Р°РґР°РЅРёСЏ</b>\n\nРЁР°Рі 1: Р’С‹Р±РµСЂРёС‚Рµ <b>РґРµРЅСЊ РЅРµРґРµР»Рё</b>:",
        reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML
    )
    return CYC_DAY

async def cyc_day(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data.startswith(("menu|", "start_")): return ConversationHandler.END
    
    context.user_data['cyc_day'] = int(q.data)
    await q.edit_message_text("РЁР°Рі 2: РќР°РїРёС€РёС‚Рµ <b>РЅР°Р·РІР°РЅРёРµ</b> Р·Р°РґР°РЅРёСЏ:", parse_mode=ParseMode.HTML)
    return CYC_NAME

async def cyc_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['cyc_name'] = update.message.text
    await update.message.reply_text("РЁР°Рі 3: РќР°РїРёС€РёС‚Рµ <b>РІСЂРµРјСЏ РЅР°С‡Р°Р»Р°</b> (<code>Р§Р§:РњРњ</code>):", parse_mode=ParseMode.HTML)
    return CYC_START

async def cyc_start_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['cyc_start'] = update.message.text.strip()
    await update.message.reply_text("РЁР°Рі 4: РќР°РїРёС€РёС‚Рµ <b>РІСЂРµРјСЏ РѕРєРѕРЅС‡Р°РЅРёСЏ</b> (<code>Р§Р§:РњРњ</code>):", parse_mode=ParseMode.HTML)
    return CYC_END

async def cyc_end_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    db.add_cyclic_task(ud['cyc_chat_id'], ud['cyc_day'], ud['cyc_name'], ud['cyc_start'], update.message.text.strip())
    kb = [[InlineKeyboardButton("Р’РµСЂРЅСѓС‚СЊСЃСЏ РІ РјРµРЅСЋ", callback_data="menu|back")]]
    await update.message.reply_text("вњ… Р РµРіСѓР»СЏСЂРЅРѕРµ Р·Р°РґР°РЅРёРµ СЃРѕС…СЂР°РЅРµРЅРѕ!", reply_markup=InlineKeyboardMarkup(kb))
    return ConversationHandler.END

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message: await update.message.reply_text("РћС‚РјРµРЅРµРЅРѕ.")
    return ConversationHandler.END

# в”Ђв”Ђв”Ђ РќР°СЃС‚СЂРѕР№РєР° РћР­ (WIZARD) в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
OE_START_DATE, OE_TZ, OE_TIME1, OE_SEQ1, OE_TIME2, OE_SEQ2 = range(1, 7)

# РљРЅРѕРїРєРё РґР»СЏ СЃР±РѕСЂС‰РёРєР° РїРѕСЃР»РµРґРѕРІР°С‚РµР»СЊРЅРѕСЃС‚Рё
OE_TASK_TYPES = ['Р‘Р°С€РЅРё', 'РЎС‚СЂР°Р¶Рё', 'РўРёС‚Р°РЅС‹', 'РџР’Рџ', 'Р—РѕР»РѕС‚Рѕ']

async def oe_setup_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    chat_id = db.get_admin_active_chat(q.from_user.id)
    if not chat_id: return ConversationHandler.END
    context.user_data['oe_chat_id'] = chat_id
    
    await q.edit_message_text(
        "рџ›Ў <b>РќР°СЃС‚СЂРѕР№РєР° РћРіРЅРµРЅРЅРѕР№ Р­РєСЃРїРµРґРёС†РёРё (21 РґРµРЅСЊ)</b>\n\n"
        "РЁР°Рі 1: РќР°РїРёС€РёС‚Рµ РґР°С‚Сѓ СЃС‚Р°СЂС‚Р° РћР­ (РїРѕРЅРµРґРµР»СЊРЅРёРє РїРµСЂРІРѕР№ РЅРµРґРµР»Рё) РІ С„РѕСЂРјР°С‚Рµ <code>Р”Р”.РњРњ.Р“Р“Р“Р“</code> (РЅР°РїСЂРёРјРµСЂ: <code>15.04.2026</code>):",
        parse_mode=ParseMode.HTML
    )
    return OE_START_DATE

async def oe_setup_date(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    try:
        dt = datetime.strptime(text, "%d.%m.%Y")
        if dt.weekday() != 0:
            await update.message.reply_text("вљ пёЏ Р’РЅРёРјР°РЅРёРµ: РґР°С‚Р° СЃС‚Р°СЂС‚Р° РґРѕР»Р¶РЅР° Р±С‹С‚СЊ РїРѕРЅРµРґРµР»СЊРЅРёРєРѕРј. РџРѕРїСЂРѕР±СѓР№С‚Рµ РµС‰Рµ СЂР°Р· РІ С„РѕСЂРјР°С‚Рµ <code>Р”Р”.РњРњ.Р“Р“Р“Р“</code>:", parse_mode=ParseMode.HTML)
            return OE_START_DATE
    except ValueError:
        await update.message.reply_text("вќЊ РћС€РёР±РєР° С„РѕСЂРјР°С‚Р°. РџРѕРїСЂРѕР±СѓР№С‚Рµ РµС‰Рµ СЂР°Р· РІ С„РѕСЂРјР°С‚Рµ <code>Р”Р”.РњРњ.Р“Р“Р“Р“</code>:", parse_mode=ParseMode.HTML)
        return OE_START_DATE
        
    context.user_data['oe_start_date'] = text
    chat_id = context.user_data['oe_chat_id']
    chat = db.get_chat(chat_id)
    current_tz = chat.get('timezone', 'Europe/Moscow')
    
    await update.message.reply_text(
        f"РЁР°Рі 2: Р’РІРµРґРёС‚Рµ <b>С‡Р°СЃРѕРІРѕР№ РїРѕСЏСЃ</b> (РЅР°РїСЂРёРјРµСЂ <code>Europe/Moscow</code> РёР»Рё <code>Asia/Yekaterinburg</code>).\n"
        f"РўРµРєСѓС‰РёР№ С‡Р°СЃРѕРІРѕР№ РїРѕСЏСЃ РіСЂСѓРїРїС‹: <b>{current_tz}</b>.\n"
        f"Р•СЃР»Рё С…РѕС‚РёС‚Рµ РѕСЃС‚Р°РІРёС‚СЊ С‚РµРєСѓС‰РёР№, РїСЂРѕСЃС‚Рѕ РЅР°РїРёС€РёС‚Рµ: <code>РѕРє</code>",
        parse_mode=ParseMode.HTML
    )
    return OE_TZ

async def oe_setup_tz(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if text.lower() != 'РѕРє':
        # РџСЂРѕСЃС‚Р°СЏ РїСЂРѕРІРµСЂРєР° РЅР° РІР°Р»РёРґРЅРѕСЃС‚СЊ tz (РѕРїС†РёРѕРЅР°Р»СЊРЅРѕ РјРѕР¶РЅРѕ РґРѕР±Р°РІРёС‚СЊ pytz)
        db.conn.execute("UPDATE chats SET timezone = ? WHERE chat_id = ?", (text, context.user_data['oe_chat_id']))
        db.conn.commit()
        
    await update.message.reply_text(
        "РЁР°Рі 3: Р’РІРµРґРёС‚Рµ <b>РІСЂРµРјСЏ РЅР°С‡Р°Р»Р° РїРµСЂРІРѕРіРѕ Р·Р°РґР°РЅРёСЏ</b> РґР»СЏ РџР•Р Р’Р«РҐ 6 Р”РќР•Р™ (РџРЅ-РЎР±) РІ С„РѕСЂРјР°С‚Рµ <code>Р§Р§:РњРњ</code> (РЅР°РїСЂРёРјРµСЂ <code>08:00</code>):",
        parse_mode=ParseMode.HTML
    )
    return OE_TIME1

async def oe_setup_time1(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['oe_time1'] = update.message.text.strip()
    context.user_data['oe_seq1'] = []
    await _send_seq_builder(update, context, "РџР•Р Р’Р«РҐ 6 Р”РќР•Р™", 'oe_seq1')
    return OE_SEQ1

async def oe_setup_seq1(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data.startswith(("menu|", "start_")): return ConversationHandler.END
    
    if q.data == "seq_done":
        if not context.user_data['oe_seq1']:
            await q.edit_message_text("вќЊ Р’С‹ РЅРµ РІС‹Р±СЂР°Р»Рё РЅРё РѕРґРЅРѕРіРѕ Р·Р°РґР°РЅРёСЏ. РџРѕРїСЂРѕР±СѓР№С‚Рµ Р·Р°РЅРѕРІРѕ С‡РµСЂРµР· РјРµРЅСЋ.")
            return ConversationHandler.END
            
        await q.edit_message_text("вњ… РЁР°Р±Р»РѕРЅ РґР»СЏ РїРµСЂРІС‹С… 6 РґРЅРµР№ СЃРѕС…СЂР°РЅРµРЅ!")
        await context.bot.send_message(
            chat_id=q.message.chat_id,
            text="РЁР°Рі 5: Р’РІРµРґРёС‚Рµ <b>РІСЂРµРјСЏ РЅР°С‡Р°Р»Р° РїРµСЂРІРѕРіРѕ Р·Р°РґР°РЅРёСЏ</b> РґР»СЏ РћРЎРўРђР›Р¬РќР«РҐ 15 Р”РќР•Р™ (СЃРѕ 2-Р№ РЅРµРґРµР»Рё) РІ С„РѕСЂРјР°С‚Рµ <code>Р§Р§:РњРњ</code> (РЅР°РїСЂРёРјРµСЂ <code>03:00</code>):",
            parse_mode=ParseMode.HTML
        )
        return OE_TIME2
    elif q.data == "seq_clear":
        context.user_data['oe_seq1'] = []
    else:
        context.user_data['oe_seq1'].append(q.data.split("|")[1])
        
    await _send_seq_builder(update, context, "РџР•Р Р’Р«РҐ 6 Р”РќР•Р™", 'oe_seq1', is_edit=True)
    return OE_SEQ1

async def oe_setup_time2(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['oe_time2'] = update.message.text.strip()
    context.user_data['oe_seq2'] = []
    await _send_seq_builder(update, context, "РћРЎРўРђР›Р¬РќР«РҐ 15 Р”РќР•Р™", 'oe_seq2')
    return OE_SEQ2

async def oe_setup_seq2(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data.startswith(("menu|", "start_")): return ConversationHandler.END
    
    if q.data == "seq_done":
        if not context.user_data['oe_seq2']:
            await q.edit_message_text("вќЊ Р’С‹ РЅРµ РІС‹Р±СЂР°Р»Рё РЅРё РѕРґРЅРѕРіРѕ Р·Р°РґР°РЅРёСЏ. РџРѕРїСЂРѕР±СѓР№С‚Рµ Р·Р°РЅРѕРІРѕ С‡РµСЂРµР· РјРµРЅСЋ.")
            return ConversationHandler.END
            
        await q.edit_message_text("вњ… РЁР°Р±Р»РѕРЅ РґР»СЏ РѕСЃС‚Р°Р»СЊРЅС‹С… РґРЅРµР№ СЃРѕС…СЂР°РЅРµРЅ!\nвЏі Р“РµРЅРµСЂРёСЂСѓСЋ РєР°РјРїР°РЅРёСЋ...")
        
        ud = context.user_data
        from oe_templates import generate_oe_campaign
        generate_oe_campaign(
            ud['oe_chat_id'], ud['oe_start_date'], 
            ud['oe_time1'], ud['oe_seq1'], 
            ud['oe_time2'], ud['oe_seq2'], db
        )
        
        kb = [[InlineKeyboardButton("Р’РµСЂРЅСѓС‚СЊСЃСЏ РІ РјРµРЅСЋ", callback_data="menu|back")]]
        await context.bot.send_message(
            chat_id=q.message.chat_id,
            text="вњ… Р Р°СЃРїРёСЃР°РЅРёРµ РћРіРЅРµРЅРЅРѕР№ Р­РєСЃРїРµРґРёС†РёРё РЅР° 21 РґРµРЅСЊ СѓСЃРїРµС€РЅРѕ СЃРіРµРЅРµСЂРёСЂРѕРІР°РЅРѕ!\nРўРµРїРµСЂСЊ РІС‹ РјРѕР¶РµС‚Рµ СѓРїСЂР°РІР»СЏС‚СЊ РёРј РІ РјРµРЅСЋ В«вљ™пёЏ РЈРїСЂР°РІР»РµРЅРёРµ РћР­В».",
            reply_markup=InlineKeyboardMarkup(kb)
        )
        return ConversationHandler.END
    elif q.data == "seq_clear":
        context.user_data['oe_seq2'] = []
    else:
        context.user_data['oe_seq2'].append(q.data.split("|")[1])
        
    await _send_seq_builder(update, context, "РћРЎРўРђР›Р¬РќР«РҐ 15 Р”РќР•Р™", 'oe_seq2', is_edit=True)
    return OE_SEQ2

async def _send_seq_builder(update: Update, context: ContextTypes.DEFAULT_TYPE, title: str, seq_key: str, is_edit: bool = False):
    seq = context.user_data.get(seq_key, [])
    seq_str = " -> ".join(seq) if seq else "РџРѕРєР° РїСѓСЃС‚Рѕ"
    
    text = (
        f"рџ›  <b>РЎР±РѕСЂРєР° С€Р°Р±Р»РѕРЅР° РґР»СЏ {title}</b>\n\n"
        f"Р’Р°С€ С‚РµРєСѓС‰РёР№ СЃРїРёСЃРѕРє:\n<code>{seq_str}</code>\n\n"
        "РќР°Р¶РёРјР°Р№С‚Рµ РЅР° РєРЅРѕРїРєРё РЅРёР¶Рµ, С‡С‚РѕР±С‹ РґРѕР±Р°РІРёС‚СЊ Р·Р°РґР°РЅРёРµ РІ СЃРїРёСЃРѕРє. РџРѕ РѕРєРѕРЅС‡Р°РЅРёРё РЅР°Р¶РјРёС‚Рµ <b>В«Р“РѕС‚РѕРІРѕВ»</b>."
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
        InlineKeyboardButton("рџ—‘ РћС‡РёСЃС‚РёС‚СЊ", callback_data="seq_clear"),
        InlineKeyboardButton("вњ… Р“РѕС‚РѕРІРѕ", callback_data="seq_done")
    ])
    
    markup = InlineKeyboardMarkup(kb)
    if is_edit:
        await update.callback_query.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    else:
        await update.message.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)

# в”Ђв”Ђв”Ђ РЈРїСЂР°РІР»РµРЅРёРµ РћР­ (РџСЂРѕСЃРјРѕС‚СЂ Рё РїР°СѓР·Р°) в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ

async def _show_oe_manage(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    chat_id = db.get_admin_active_chat(q.from_user.id)
    if not chat_id:
        if q:
            await q.edit_message_text("вљ пёЏ РЎРЅР°С‡Р°Р»Р° РІС‹Р±РµСЂРёС‚Рµ РіСЂСѓРїРїСѓ РІ РјРµРЅСЋ: <b>В«рџ”„ Р’С‹Р±СЂР°С‚СЊ РіСЂСѓРїРїСѓВ»</b>.", parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("рџ”™ РќР°Р·Р°Рґ", callback_data="menu|back")]]))
        return
    
    tz = get_chat_tz(chat_id)
    now = datetime.now(tz)
    today_str = now.strftime("%d.%m.%Y")
    
    is_paused = db.is_oe_paused(chat_id)
    
    tasks = db.get_oe_tasks_for_date(chat_id, today_str)
    
    text = f"вљ™пёЏ <b>РЈРїСЂР°РІР»РµРЅРёРµ РћР­</b>\n\nрџ“… <b>РЎРµРіРѕРґРЅСЏ ({today_str}):</b>\n"
    if is_paused:
        text += "вљ пёЏ <b>Р РђРЎРџРРЎРђРќРР• РќРђ РџРђРЈР—Р• (Р’РѕРµРЅРЅРѕРµ РїРѕР»РѕР¶РµРЅРёРµ)</b>\nРЈРІРµРґРѕРјР»РµРЅРёСЏ РїСЂРёС…РѕРґРёС‚СЊ РЅРµ Р±СѓРґСѓС‚.\n\n"
    
    if not tasks:
        text += "РќРµС‚ Р°РєС‚РёРІРЅС‹С… Р·Р°РґР°РЅРёР№ РћР­.\n"
    else:
        for t in tasks:
            status_ico = "вњ…" if t['status'] == 'completed' else "в–¶пёЏ"
            text += f"{status_ico} <code>{t['start_time']}</code> {t['name']} (ID:{t['id']})\n"
            
    text += "\nР’С‹Р±РµСЂРёС‚Рµ РґРµР№СЃС‚РІРёРµ:"
    
    kb = []
    if is_paused:
        kb.append([InlineKeyboardButton("в–¶пёЏ Р’РѕР·РѕР±РЅРѕРІРёС‚СЊ СЂР°СЃРїРёСЃР°РЅРёРµ", callback_data="oemng|resume")])
    else:
        kb.append([InlineKeyboardButton("вЏё РџР°СѓР·Р° СЂР°СЃРїРёСЃР°РЅРёСЏ (Р’РѕР№РЅР°)", callback_data="oemng|pause")])
        
    kb.append([InlineKeyboardButton("рџ—‘ РЈРґР°Р»РёС‚СЊ Р·Р°РґР°РЅРёРµ", callback_data="oemng|delete")])
    kb.append([InlineKeyboardButton("рџ”™ РќР°Р·Р°Рґ", callback_data="menu|back")])
    
    if update.callback_query:
        try:
            await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        except Exception:
            pass # РРіРЅРѕСЂРёСЂСѓРµРј BadRequest (Message is not modified)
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
        text = "Р’С‹ РІРѕР·РѕР±РЅРѕРІР»СЏРµС‚Рµ СЂР°СЃРїРёСЃР°РЅРёРµ.\n<b>РљР°РєРѕРµ Р·Р°РґР°РЅРёРµ РІС‹ Р±СѓРґРµС‚Рµ СЃС‚Р°РІРёС‚СЊ РџР РЇРњРћ РЎР•Р™Р§РђРЎ?</b>\nР‘РѕС‚ РїРµСЂРµСЃС‡РёС‚Р°РµС‚ РІСЃС‘ РѕСЃС‚Р°РІС€РµРµСЃСЏ СЂР°СЃРїРёСЃР°РЅРёРµ РЅР° СЃРµРіРѕРґРЅСЏ, РѕС‚С‚Р°Р»РєРёРІР°СЏСЃСЊ РѕС‚ С‚РµРєСѓС‰РµРіРѕ РІСЂРµРјРµРЅРё."
        kb = []
        row = []
        for t in OE_TASK_TYPES:
            row.append(InlineKeyboardButton(t, callback_data=f"oemng|resume_with|{t}"))
            if len(row) == 2:
                kb.append(row)
                row = []
        if row: kb.append(row)
        kb.append([InlineKeyboardButton("РћС‚РјРµРЅР°", callback_data="menu|oe_manage")])
        await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        
    elif action == "resume_with":
        task_name = parts[2]
        from oe_templates import TASK_TYPES
        
        # РџРѕР»СѓС‡Р°РµРј РІСЃРµ РѕСЃС‚Р°РІС€РёРµСЃСЏ Р·Р°РґР°С‡Рё РЅР° СЃРµРіРѕРґРЅСЏ
        tasks = db.get_oe_tasks_for_date(chat_id, today_str)
        pending_tasks = [t for t in tasks if t['status'] not in ('completed', 'skipped')]
        
        if not pending_tasks:
            db.set_oe_paused(chat_id, False)
            await q.edit_message_text("вњ… Р Р°СЃРїРёСЃР°РЅРёРµ РІРѕР·РѕР±РЅРѕРІР»РµРЅРѕ, РЅРѕ РЅР° СЃРµРіРѕРґРЅСЏ Р·Р°РґР°РЅРёР№ Р±РѕР»СЊС€Рµ РЅРµС‚.")
            return
            
        # РќР°С‡РёРЅР°РµРј РїРµСЂРµСЃС‡РµС‚ СЃ С‚РµРєСѓС‰РµРіРѕ РІСЂРµРјРµРЅРё
        current_dt = now
        
        for t in pending_tasks:
            # РџРµСЂРІРѕРµ Р·Р°РґР°РЅРёРµ Р±СѓРґРµС‚ С‚РµРј, РєРѕС‚РѕСЂРѕРµ РІС‹Р±СЂР°Р» СЋР·РµСЂ, РµСЃР»Рё СЌС‚Рѕ РїРµСЂРІС‹Р№ РїСЂРѕС…РѕРґ? 
            # РќРµС‚, СЋР·РµСЂ СЃС‚Р°РІРёС‚ РЎР•Р™Р§РђРЎ Р·Р°РґР°С‡Сѓ task_name.
            # Р•СЃР»Рё С‚РµРєСѓС‰Р°СЏ РїРµСЂРІР°СЏ Р·Р°РґР°С‡Р° РІ СЂР°СЃРїРёСЃР°РЅРёРё РЅРµ СЃРѕРІРїР°РґР°РµС‚, РјС‹ РјРѕР¶РµРј РїСЂРѕСЃС‚Рѕ РїРѕРјРµРЅСЏС‚СЊ РµС‘ С‚РёРї, РёР»Рё РѕСЃС‚Р°РІРёС‚СЊ РєР°Рє РµСЃС‚СЊ.
            # Р’ РўР— СЃРєР°Р·Р°РЅРѕ "Р’С‹Р±РёСЂР°РµС‚ Р‘Р°С€РЅРё, Р±РѕС‚ РіРµРЅРµСЂРёСЂСѓРµС‚ РЅРѕРІРѕРµ РІСЂРµРјСЏ". Р”Р°РІР°Р№С‚Рµ РїСЂРѕСЃС‚Рѕ СЃРґРІРёРіР°С‚СЊ СЃС‚Р°СЂС‚ РџР•Р Р’РћР™ Р·Р°РґР°С‡Рё РЅР° РЎР•Р™Р§РђРЎ.
            pass
            
        # РќР° СЃР°РјРѕРј РґРµР»Рµ, РЅСѓР¶РЅРѕ Р·Р°РјРµРЅРёС‚СЊ РџР•Р Р’РЈР® РЅРµРІС‹РїРѕР»РЅРµРЅРЅСѓСЋ Р·Р°РґР°С‡Сѓ РЅР° РІС‹Р±СЂР°РЅРЅСѓСЋ, Рё РїРµСЂРµСЃС‡РёС‚Р°С‚СЊ РІСЂРµРјСЏ РґР»СЏ РІСЃРµС….
        first_task = pending_tasks[0]
        db.conn.execute("UPDATE oe_tasks SET name = ? WHERE id = ?", (task_name, first_task['id']))
        pending_tasks[0]['name'] = task_name
        
        for t in pending_tasks:
            duration = TASK_TYPES.get(t['name'], 150)
            start_str = current_dt.strftime('%H:%M')
            end_dt = current_dt + timedelta(minutes=duration)
            end_str = end_dt.strftime('%H:%M')
            
            db.update_oe_task_times(t['id'], start_str, end_str, today_str) # TODO: РµСЃР»Рё РїРµСЂРµС…РѕРґРёС‚ Р·Р° РїРѕР»РЅРѕС‡СЊ, РјРѕР¶РЅРѕ РјРµРЅСЏС‚СЊ task_date
            current_dt = end_dt
            
        db.set_oe_paused(chat_id, False)
        
        # РЈРІРµРґРѕРјР»СЏРµРј РіСЂСѓРїРїСѓ
        chat = db.get_chat(chat_id)
        thread_id = chat.get('cyclic_thread_id')
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text=f"в–¶пёЏ <b>РћРіРЅРµРЅРЅР°СЏ Р­РєСЃРїРµРґРёС†РёСЏ РІРѕР·РѕР±РЅРѕРІР»РµРЅР°!</b>\n\nвљ”пёЏ РўРµРєСѓС‰РµРµ Р·Р°РґР°РЅРёРµ: <b>{task_name}</b>",
                parse_mode=ParseMode.HTML,
                message_thread_id=thread_id
            )
        except: pass
        
        await _show_oe_manage(update, context)
        
    elif action == "delete":
        tasks = db.get_oe_tasks_for_date(chat_id, today_str)
        pending_tasks = [t for t in tasks if t['status'] not in ('completed', 'skipped')]
        if not pending_tasks:
            await q.edit_message_text("РќР° СЃРµРіРѕРґРЅСЏ РЅРµС‚ Р·Р°РґР°РЅРёР№ РґР»СЏ СѓРґР°Р»РµРЅРёСЏ.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("РќР°Р·Р°Рґ", callback_data="menu|oe_manage")]]))
            return
            
        text = "Р’С‹Р±РµСЂРёС‚Рµ Р·Р°РґР°РЅРёРµ, РєРѕС‚РѕСЂРѕРµ РЅСѓР¶РЅРѕ <b>СѓРґР°Р»РёС‚СЊ (РїСЂРѕРїСѓСЃС‚РёС‚СЊ)</b>. РќР° РµРіРѕ РјРµСЃС‚Рµ Р±СѓРґРµС‚ РѕРєРЅРѕ (РїР°СѓР·Р°)."
        kb = []
        for t in pending_tasks:
            kb.append([InlineKeyboardButton(f"вќЊ {t['start_time']} - {t['name']}", callback_data=f"oemng|del_confirm|{t['id']}")])
        kb.append([InlineKeyboardButton("РћС‚РјРµРЅР°", callback_data="menu|oe_manage")])
        await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        
    elif action == "del_confirm":
        task_id = int(parts[2])
        db.delete_oe_task(task_id)
        await q.edit_message_text("вњ… Р—Р°РґР°РЅРёРµ СѓРґР°Р»РµРЅРѕ.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("РќР°Р·Р°Рґ", callback_data="menu|oe_manage")]]))

# в”Ђв”Ђв”Ђ РњРµРЅСЋ В«РџР»Р°РЅ РЅР° РґРµРЅСЊВ» в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ

async def _show_daily_plan_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    chat_id = db.get_admin_active_chat(q.from_user.id)
    if not chat_id:
        await q.edit_message_text(
            "вљ пёЏ РЎРЅР°С‡Р°Р»Р° РІС‹Р±РµСЂРёС‚Рµ РіСЂСѓРїРїСѓ.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("рџ”™ РќР°Р·Р°Рґ", callback_data="menu|back")]])
        )
        return

    # РџРѕРєР°Р·С‹РІР°РµРј Р·Р°РїР»Р°РЅРёСЂРѕРІР°РЅРЅС‹Рµ РїР»Р°РЅС‹
    todos = db.get_upcoming_todos(chat_id)
    text = "рџ“… <b>РџР»Р°РЅС‹ РЅР° РґРµРЅСЊ</b>\n\n"
    if todos:
        for t in todos:
            text += f"вЏ° <code>{t['publish_time']}</code> ({t['date']}):\n{t['content'][:80]}вЂ¦\n[ID:{t['id']}]\n\n"
    else:
        text += "РќРµС‚ Р·Р°РїР»Р°РЅРёСЂРѕРІР°РЅРЅС‹С… РїР»Р°РЅРѕРІ.\n\n"

    ai_hint = ""
    if NVIDIA_API_KEY:
        ai_hint = "\nрџ’Ў Р’С‹ РјРѕР¶РµС‚Рµ <b>РЅР°РґРёРєС‚РѕРІР°С‚СЊ РіРѕР»РѕСЃРѕРІРѕРµ СЃРѕРѕР±С‰РµРЅРёРµ</b> РёР»Рё РЅР°РїРёСЃР°С‚СЊ С‚РµРєСЃС‚ вЂ” Р±РѕС‚ СЂР°СЃРїРѕР·РЅР°РµС‚ РµРіРѕ Рё СЃРѕР·РґР°СЃС‚ РїР»Р°РЅ Р°РІС‚РѕРјР°С‚РёС‡РµСЃРєРё!"
    else:
        ai_hint = "\nвљ пёЏ AI (Gemini) РЅРµ РЅР°СЃС‚СЂРѕРµРЅ. Р”РѕР±Р°РІСЊС‚Рµ РїРµСЂРµРјРµРЅРЅСѓСЋ NVIDIA_API_KEY РґР»СЏ РіРѕР»РѕСЃРѕРІРѕРіРѕ РІРІРѕРґР°."

    text += ai_hint

    kb = [
        [InlineKeyboardButton("вњЏпёЏ РќР°РїРёСЃР°С‚СЊ РїР»Р°РЅ РІСЂСѓС‡РЅСѓСЋ", callback_data="plan|manual")],
        [InlineKeyboardButton("рџ—‘ РЈРґР°Р»РёС‚СЊ РїР»Р°РЅ", callback_data="plan|delete_list")] if todos else [],
        [InlineKeyboardButton("рџ”™ РќР°Р·Р°Рґ", callback_data="menu|back")]
    ]
    kb = [row for row in kb if row]  # СѓР±РёСЂР°РµРј РїСѓСЃС‚С‹Рµ СЃС‚СЂРѕРєРё

    await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)


async def daily_plan_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """РћР±СЂР°Р±Р°С‚С‹РІР°РµС‚ РєРЅРѕРїРєРё РІ РјРµРЅСЋ РїР»Р°РЅР° РЅР° РґРµРЅСЊ."""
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
            "вњЏпёЏ <b>РЎРѕР·РґР°РЅРёРµ РїР»Р°РЅР° РЅР° РґРµРЅСЊ</b>\n\n"
            "РќР°РїРёС€РёС‚Рµ С‚РµРєСЃС‚ РїР»Р°РЅР°. Р’С‹ РјРѕР¶РµС‚Рµ РїРёСЃР°С‚СЊ РІ СЃРІРѕР±РѕРґРЅРѕР№ С„РѕСЂРјРµ вЂ” "
            "Р±РѕС‚ РѕС„РѕСЂРјРёС‚ РµРіРѕ РєСЂР°СЃРёРІРѕ.\n\n"
            "<i>РР»Рё РЅР°Р¶РјРёС‚Рµ РѕС‚РјРµРЅСѓ, С‡С‚РѕР±С‹ РІРµСЂРЅСѓС‚СЊСЃСЏ.</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("вќЊ РћС‚РјРµРЅР°", callback_data="menu|daily_plan")]])
        )

    elif action == "delete_list":
        todos = db.get_upcoming_todos(chat_id)
        if not todos:
            await q.edit_message_text("РќРµС‚ РїР»Р°РЅРѕРІ РґР»СЏ СѓРґР°Р»РµРЅРёСЏ.")
            return
        kb = [[InlineKeyboardButton(f"рџ—‘ {t['date']} {t['publish_time']}", callback_data=f"plan|del|{t['id']}")]
              for t in todos]
        kb.append([InlineKeyboardButton("рџ”™ РќР°Р·Р°Рґ", callback_data="menu|daily_plan")])
        await q.edit_message_text(
            "Р’С‹Р±РµСЂРёС‚Рµ РїР»Р°РЅ РґР»СЏ СѓРґР°Р»РµРЅРёСЏ:",
            reply_markup=InlineKeyboardMarkup(kb)
        )

    elif action == "del":
        todo_id = int(q.data.split("|")[2])
        db.delete_todo(todo_id)
        await q.edit_message_text(
            "вњ… РџР»Р°РЅ СѓРґР°Р»С‘РЅ.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("рџ”™ РќР°Р·Р°Рґ", callback_data="menu|daily_plan")]])
        )

    elif action == "confirm":
        # plan_data|confirm|HH:MM вЂ” РїРѕРґС‚РІРµСЂР¶РґР°РµРј СЃРѕС…СЂР°РЅРµРЅРёРµ
        parts = q.data.split("|")
        publish_time = parts[2] if len(parts) > 2 else "08:00"
        plan_text = context.user_data.get('pending_plan_text', '')
        if not plan_text:
            await q.edit_message_text("вљ пёЏ РўРµРєСЃС‚ РїР»Р°РЅР° РЅРµ РЅР°Р№РґРµРЅ. РџРѕРїСЂРѕР±СѓР№С‚Рµ Р·Р°РЅРѕРІРѕ.")
            return

        tz = get_chat_tz(chat_id)
        today = datetime.now(tz).strftime("%d.%m.%Y")
        plan_text_final = plan_text.replace("{date}", today)

        db.add_todo(chat_id, today, publish_time, plan_text_final)
        context.user_data.pop('pending_plan_text', None)
        context.user_data.pop('plan_state', None)

        await q.edit_message_text(
            f"вњ… <b>РџР»Р°РЅ СЃРѕС…СЂР°РЅС‘РЅ!</b>\nРћРЅ Р±СѓРґРµС‚ РѕРїСѓР±Р»РёРєРѕРІР°РЅ РІ <code>{publish_time}</code>.\n\n"
            f"РџСЂРµРґРїСЂРѕСЃРјРѕС‚СЂ:\n{plan_text_final[:300]}вЂ¦",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("рџ”™ Р’ РјРµРЅСЋ", callback_data="menu|daily_plan")]])
        )

    elif action == "send_now":
        plan_text = context.user_data.get('pending_plan_text', '')
        if not plan_text:
            await q.edit_message_text("вљ пёЏ РўРµРєСЃС‚ РїР»Р°РЅР° РЅРµ РЅР°Р№РґРµРЅ.")
            return

        tz = get_chat_tz(chat_id)
        today = datetime.now(tz).strftime("%d.%m.%Y")
        plan_text_final = plan_text.replace("{date}", today)

        chat_row = db.get_chat(chat_id)
        thread_id = chat_row.get('cyclic_thread_id') if chat_row else None

        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text=f"рџ“‹ <b>РџР›РђРќ РќРђ Р”Р•РќР¬</b>\n\n{plan_text_final}",
                parse_mode=ParseMode.HTML,
                message_thread_id=thread_id
            )
            context.user_data.pop('pending_plan_text', None)
            context.user_data.pop('plan_state', None)
            await q.edit_message_text(
                "вњ… <b>РџР»Р°РЅ РѕРїСѓР±Р»РёРєРѕРІР°РЅ РІ РіСЂСѓРїРїСѓ!</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("рџ”™ Р’ РјРµРЅСЋ", callback_data="menu|daily_plan")]])
            )
        except Exception as e:
            await q.edit_message_text(
                f"вљ пёЏ РћС€РёР±РєР° РїСѓР±Р»РёРєР°С†РёРё: {e}\n\nРџСЂРѕРІРµСЂСЊС‚Рµ, С‡С‚Рѕ Р±РѕС‚ вЂ” Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂ РіСЂСѓРїРїС‹.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("рџ”™ Р’ РјРµРЅСЋ", callback_data="menu|daily_plan")]])
            )


async def _save_plan_and_confirm(update_or_query, context, plan_text: str, publish_time: str):
    """РџРѕРєР°Р·С‹РІР°РµС‚ РїСЂРµРІСЊСЋ РїР»Р°РЅР° Рё РєРЅРѕРїРєРё 'РћС‚РїСЂР°РІРёС‚СЊ СЃРµР№С‡Р°СЃ' / 'Р—Р°РїР»Р°РЅРёСЂРѕРІР°С‚СЊ'."""
    context.user_data['pending_plan_text'] = plan_text
    context.user_data['plan_state'] = 'confirming'

    preview = plan_text[:400] + ("вЂ¦" if len(plan_text) > 400 else "")
    text = (
        f"рџ“‹ <b>РџСЂРµРґРїСЂРѕСЃРјРѕС‚СЂ РїР»Р°РЅР°:</b>\n\n{preview}\n\n"
        f"Р§С‚Рѕ СЃРґРµР»Р°С‚СЊ СЃ СЌС‚РёРј РїР»Р°РЅРѕРј?"
    )
    kb = [
        [InlineKeyboardButton("рџ“¤ РћС‚РїСЂР°РІРёС‚СЊ СЃРµР№С‡Р°СЃ", callback_data="plan|send_now")],
        [InlineKeyboardButton(f"вЏ° Р—Р°РїР»Р°РЅРёСЂРѕРІР°С‚СЊ РЅР° {publish_time}", callback_data=f"plan|confirm|{publish_time}")],
        [InlineKeyboardButton("вќЊ РћС‚РјРµРЅР°", callback_data="menu|daily_plan")]
    ]
    markup = InlineKeyboardMarkup(kb)

    if isinstance(update_or_query, Update):
        await update_or_query.message.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    else:
        # СЌС‚Рѕ callback_query
        await update_or_query.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)


# в”Ђв”Ђв”Ђ РћР±СЂР°Р±РѕС‚С‡РёРє С‚РµРєСЃС‚РѕРІС‹С… Рё РіРѕР»РѕСЃРѕРІС‹С… СЃРѕРѕР±С‰РµРЅРёР№ РѕС‚ Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂРѕРІ в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ

async def handle_admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != Chat.PRIVATE:
        return
    if not await is_admin(update, context):
        return

    state = context.user_data.get('plan_state')
    text = update.message.text

    if state == 'waiting_text':
        await _process_plan_text(update, context, text)
        return

    if not NVIDIA_API_KEY:
        return

    thinking_msg = await update.message.reply_text("рџ¤– РђРЅР°Р»РёР·РёСЂСѓСЋвЂ¦")
    try:
        from ai_handler import analyze_intent
        chat_id = db.get_admin_active_chat(update.effective_user.id)
        tz = get_chat_tz(chat_id) if chat_id else DEFAULT_TZ
        today_str = datetime.now(tz).strftime("%d.%m.%Y")
        intent_data = await analyze_intent(text, today_str)
        await _handle_intent(update, context, intent_data, text, thinking_msg, chat_id)
    except Exception as e:
        await thinking_msg.edit_text(f"вљ пёЏ РћС€РёР±РєР° AI: {e}")


async def handle_admin_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != Chat.PRIVATE:
        return
    if not await is_admin(update, context):
        return

    if not NVIDIA_API_KEY:
        await update.message.reply_text(
            "вљ пёЏ Р“РѕР»РѕСЃРѕРІС‹Рµ СЃРѕРѕР±С‰РµРЅРёСЏ РЅРµРґРѕСЃС‚СѓРїРЅС‹ вЂ” AI (Gemini) РЅРµ РЅР°СЃС‚СЂРѕРµРЅ.\n"
            "Р”РѕР±Р°РІСЊС‚Рµ РїРµСЂРµРјРµРЅРЅСѓСЋ <code>NVIDIA_API_KEY</code> РЅР° Railway.",
            parse_mode=ParseMode.HTML
        )
        return

    thinking_msg = await update.message.reply_text("рџЋ™ Р Р°СЃРїРѕР·РЅР°СЋ РіРѕР»РѕСЃРѕРІРѕРµвЂ¦")
    try:
        voice = update.message.voice
        file = await context.bot.get_file(voice.file_id)

        from ai_handler import transcribe_voice, analyze_intent
        transcript = await transcribe_voice(file.file_path)
        await thinking_msg.edit_text(
            f"рџ“ќ Р Р°СЃРїРѕР·РЅР°РЅРѕ: <i>{transcript}</i>\n\nрџ¤– РђРЅР°Р»РёР·РёСЂСѓСЋвЂ¦",
            parse_mode=ParseMode.HTML
        )
        chat_id = db.get_admin_active_chat(update.effective_user.id)
        tz = get_chat_tz(chat_id) if chat_id else DEFAULT_TZ
        today_str = datetime.now(tz).strftime("%d.%m.%Y")
        intent_data = await analyze_intent(transcript, today_str)
        await _handle_intent(update, context, intent_data, transcript, thinking_msg, chat_id)
    except Exception as e:
        logger.error(f"[Voice] {e}")
        await thinking_msg.edit_text(f"вљ пёЏ РћС€РёР±РєР°: {e}")


async def _handle_intent(update: Update, context: ContextTypes.DEFAULT_TYPE,
                         intent_data: dict, original_text: str,
                         thinking_msg, chat_id: int):
    """Р¦РµРЅС‚СЂР°Р»СЊРЅС‹Р№ РґРёСЃРїРµС‚С‡РµСЂ РЅР°РјРµСЂРµРЅРёР№ AI."""
    intent = intent_data.get('intent', 'unknown')
    DAY_NAMES_SHORT = ['РџРЅ', 'Р’С‚', 'РЎСЂ', 'Р§С‚', 'РџС‚', 'РЎР±', 'Р’СЃ']

    # в”Ђв”Ђ Р Р°Р·РѕРІРѕРµ СЃРѕР±С‹С‚РёРµ в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
    if intent == 'add_event':
        if not chat_id:
            await thinking_msg.edit_text("вљ пёЏ РЎРЅР°С‡Р°Р»Р° РІС‹Р±РµСЂРёС‚Рµ РіСЂСѓРїРїСѓ РІ РјРµРЅСЋ /start.")
            return
        name = intent_data.get('name', 'РќРµРёР·РІРµСЃС‚РЅРѕРµ СЃРѕР±С‹С‚РёРµ')
        date_str = intent_data.get('date', '')
        time_str = intent_data.get('time', '12:00')
        notify_a = intent_data.get('notify_admins', '30,15,5')
        notify_p = intent_data.get('notify_players', '0')

        if not date_str:
            await thinking_msg.edit_text(
                f"вќ“ РќРµ РїРѕРЅСЏР» РґР°С‚Сѓ. РЈС‚РѕС‡РЅРёС‚Рµ: \"РџРѕСЃС‚Р°РІСЊ {name} <b>Р·Р°РІС‚СЂР°</b> РІ 15:00\"",
                parse_mode=ParseMode.HTML
            )
            return

        task_id = db.add_event_task(chat_id, name, date_str, time_str, notify_a, notify_p)
        await thinking_msg.edit_text(
            f"вњ… <b>РЎРѕР±С‹С‚РёРµ РґРѕР±Р°РІР»РµРЅРѕ!</b>\n\n"
            f"рџ”Ґ <b>{name}</b>\n"
            f"рџ“… {date_str} РІ <code>{time_str}</code>\n"
            f"рџ”” РЈРІРµРґРѕРјР»РµРЅРёСЏ Р°РґРјРёРЅР°Рј: Р·Р° {notify_a} РјРёРЅСѓС‚ РґРѕ СЃС‚Р°СЂС‚Р°",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("рџ“‹ РЎРїРёСЃРѕРє Р·Р°РґР°РЅРёР№", callback_data="menu|list_tasks")],
                [InlineKeyboardButton("рџЏ  Р“Р»Р°РІРЅРѕРµ РјРµРЅСЋ", callback_data="menu|back")]
            ])
        )

    # в”Ђв”Ђ Р¦РёРєР»РёС‡РЅРѕРµ Р·Р°РґР°РЅРёРµ в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
    elif intent == 'add_cyclic':
        if not chat_id:
            await thinking_msg.edit_text("вљ пёЏ РЎРЅР°С‡Р°Р»Р° РІС‹Р±РµСЂРёС‚Рµ РіСЂСѓРїРїСѓ РІ РјРµРЅСЋ /start.")
            return
        name = intent_data.get('name', 'РќРµРёР·РІРµСЃС‚РЅРѕРµ Р·Р°РґР°РЅРёРµ')
        day = intent_data.get('day_of_week', 0)
        start_t = intent_data.get('start_time', '12:00')
        end_t = intent_data.get('end_time', '14:30')

        db.add_cyclic_task(chat_id, day, name, start_t, end_t)
        day_name = DAY_NAMES_SHORT[day] if 0 <= day <= 6 else str(day)
        await thinking_msg.edit_text(
            f"вњ… <b>Р РµРіСѓР»СЏСЂРЅРѕРµ Р·Р°РґР°РЅРёРµ РґРѕР±Р°РІР»РµРЅРѕ!</b>\n\n"
            f"вљ”пёЏ <b>{name}</b>\n"
            f"рџ“… РљР°Р¶РґС‹Р№ <b>{day_name}</b>\n"
            f"вЏ° <code>{start_t} вЂ“ {end_t}</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("рџ“‹ РЎРїРёСЃРѕРє Р·Р°РґР°РЅРёР№", callback_data="menu|list_tasks")],
                [InlineKeyboardButton("рџЏ  Р“Р»Р°РІРЅРѕРµ РјРµРЅСЋ", callback_data="menu|back")]
            ])
        )

    # в”Ђв”Ђ РџР»Р°РЅ РЅР° РґРµРЅСЊ в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
    elif intent == 'daily_plan':
        publish_time = intent_data.get('publish_time') or '08:00'
        plan_text = intent_data.get('content') or original_text
        await thinking_msg.delete()
        await _save_plan_and_confirm(update, context, plan_text, publish_time)

    # в”Ђв”Ђ РќРµРїРѕРЅСЏС‚РЅРѕ в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
    else:
        await thinking_msg.edit_text(
            "рџ¤– РќРµ РїРѕРЅСЏР» Р·Р°РїСЂРѕСЃ. РџСЂРёРјРµСЂС‹ Р±С‹СЃС‚СЂС‹С… РєРѕРјР°РЅРґ:\n\n"
            'вЂў <i>"РџРѕСЃС‚Р°РІСЊ Р‘Р°С€РЅРё Р·Р°РІС‚СЂР° РІ 15:00"</i>\n'
            'вЂў <i>"Р”РѕР±Р°РІСЊ Р—РѕР»РѕС‚Рѕ РєР°Р¶РґСѓСЋ СЃСЂРµРґСѓ СЃ 20:00 РґРѕ 22:30"</i>\n'
            'вЂў <i>"РџР»Р°РЅ РЅР° РґРµРЅСЊ: 1. РўРёС‚Р°РЅС‹, 2. РЎС‚СЂР°Р¶Рё, 3. Р‘Р°С€РЅРё"</i>',
            parse_mode=ParseMode.HTML
        )


async def _process_plan_text(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    """РћР±СЂР°Р±Р°С‚С‹РІР°РµС‚ С‚РµРєСЃС‚ РїР»Р°РЅР° (РІРІРµРґС‘РЅРЅС‹Р№ РІСЂСѓС‡РЅСѓСЋ РёР»Рё РёР· РіРѕР»РѕСЃР°)."""
    context.user_data['plan_state'] = 'processing'

    if NVIDIA_API_KEY:
        thinking_msg = await update.message.reply_text("рџ¤– РћС„РѕСЂРјР»СЏСЋ РїР»Р°РЅвЂ¦")
        try:
            chat_id = context.user_data.get('plan_chat_id')
            chat_row = db.get_chat(chat_id) if chat_id else None
            chat_title = chat_row['chat_title'] if chat_row else "Р°Р»СЊСЏРЅСЃР°"
            from ai_handler import generate_daily_plan
            plan_text = await generate_daily_plan(text, chat_title)
            await thinking_msg.delete()
        except Exception as e:
            plan_text = text
            await thinking_msg.edit_text(f"вљ пёЏ AI РЅРµРґРѕСЃС‚СѓРїРµРЅ, СЃРѕС…СЂР°РЅСЏРµРј РєР°Рє РµСЃС‚СЊ: {e}")
    else:
        plan_text = text

    await _save_plan_and_confirm(update, context, plan_text, "08:00")


# в”Ђв”Ђв”Ђ РРЅРёС†РёР°Р»РёР·Р°С†РёСЏ в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ

async def post_init(application: Application):
    # РђРІС‚РѕРјР°С‚РёС‡РµСЃРєРё СѓСЃС‚Р°РЅР°РІР»РёРІР°РµРј СЃРїРёСЃРѕРє РєРѕРјР°РЅРґ РґР»СЏ РєРЅРѕРїРєРё Menu (СѓРґР°Р»СЏСЏ СЃС‚Р°СЂС‹Рµ)
    from telegram import BotCommand
    commands = [
        BotCommand("start", "Р“Р»Р°РІРЅРѕРµ РјРµРЅСЋ (РґР»СЏ Р°РґРјРёРЅРѕРІ)"),
        BotCommand("schedule", "Р Р°СЃРїРёСЃР°РЅРёРµ РЅР° СЃРµРіРѕРґРЅСЏ"),
        BotCommand("week", "Р Р°СЃРїРёСЃР°РЅРёРµ РЅР° РЅРµРґРµР»СЋ"),
        BotCommand("setchat", "РџРѕРґРєР»СЋС‡РёС‚СЊ РіСЂСѓРїРїСѓ Рє Р±РѕС‚Сѓ"),
        BotCommand("set_oe_topic", "РўРµРјР° РґР»СЏ РћР­ (РІРЅСѓС‚СЂРё С‚РѕРїРёРєР°)"),
        BotCommand("set_event_topic", "РўРµРјР° РґР»СЏ СЃРѕР±С‹С‚РёР№ (РІРЅСѓС‚СЂРё С‚РѕРїРёРєР°)")
    ]
    await application.bot.set_my_commands(commands)
    logger.info("РљРѕРјР°РЅРґС‹ Р±РѕС‚Р° СѓСЃРїРµС€РЅРѕ РѕР±РЅРѕРІР»РµРЅС‹.")

# в”Ђв”Ђв”Ђ РўРѕС‡РєР° РІС…РѕРґР° в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ

def main():
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("setchat", cmd_setchat))
    app.add_handler(CommandHandler("set_oe_topic", cmd_set_oe_topic))
    app.add_handler(CommandHandler("set_event_topic", cmd_set_event_topic))
    app.add_handler(CommandHandler("schedule", cmd_schedule))
    app.add_handler(CommandHandler("week", cmd_week))
    
    app.add_handler(CallbackQueryHandler(menu_callback, pattern=r"^menu\|"))
    app.add_handler(CallbackQueryHandler(setgroup_callback, pattern=r"^setgroup\|"))
    app.add_handler(CallbackQueryHandler(admin_confirm_callback, pattern=r"^admin_take\||^admin_done\||^admin_finish_event\|"))
    app.add_handler(CallbackQueryHandler(oe_manage_callback, pattern=r"^oemng\|"))
    app.add_handler(CallbackQueryHandler(daily_plan_callback, pattern=r"^plan\|"))
    
    # РћР±СЂР°Р±РѕС‚С‡РёРє AI: РіРѕР»РѕСЃРѕРІС‹Рµ РѕС‚ Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂРѕРІ РІ Р»РёС‡РєРµ (РіРѕР»РѕСЃ РЅРµ РїРµСЂРµС…РІР°С‚С‹РІР°РµС‚СЃСЏ ConvHandler)
    app.add_handler(MessageHandler(filters.VOICE & filters.ChatType.PRIVATE, handle_admin_voice))
    
    oe_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(oe_setup_start, pattern=r"^start_oe_setup$")],
        states={
            OE_START_DATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, oe_setup_date)],
            OE_TZ: [MessageHandler(filters.TEXT & ~filters.COMMAND, oe_setup_tz)],
            OE_TIME1: [MessageHandler(filters.TEXT & ~filters.COMMAND, oe_setup_time1)],
            OE_SEQ1: [CallbackQueryHandler(oe_setup_seq1)],
            OE_TIME2: [MessageHandler(filters.TEXT & ~filters.COMMAND, oe_setup_time2)],
            OE_SEQ2: [CallbackQueryHandler(oe_setup_seq2)],
        },
        fallbacks=[CommandHandler("cancel", cancel), CommandHandler("start", cancel)]
    )
    app.add_handler(oe_conv)
    
    ev_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(ev_start, pattern=r"^start_add_event$")],
        states={
            EV_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, ev_name)],
            EV_DATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, ev_date)],
            EV_ADMIN_NOTIFY: [CallbackQueryHandler(ev_admin_notify)],
            EV_PLAYER_NOTIFY: [CallbackQueryHandler(ev_player_notify)],
        },
        fallbacks=[CommandHandler("cancel", cancel), CommandHandler("start", cancel)]
    )
    app.add_handler(ev_conv)

    cyc_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(cyc_start, pattern=r"^start_add_cyclic$")],
        states={
            CYC_DAY: [CallbackQueryHandler(cyc_day)],
            CYC_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, cyc_name)],
            CYC_START: [MessageHandler(filters.TEXT & ~filters.COMMAND, cyc_start_time)],
            CYC_END: [MessageHandler(filters.TEXT & ~filters.COMMAND, cyc_end_time)],
        },
        fallbacks=[CommandHandler("cancel", cancel), CommandHandler("start", cancel)]
    )
    app.add_handler(cyc_conv)
    
    # Scheduler integration will go here
    from scheduler import TaskScheduler
    scheduler = TaskScheduler(app.bot)
    
    async def scheduler_job(context: ContextTypes.DEFAULT_TYPE):
        await scheduler._check_tasks()
        
    app.job_queue.run_repeating(scheduler_job, interval=30, first=5)
    
    # AI С‚РµРєСЃС‚РѕРІС‹Р№ РѕР±СЂР°Р±РѕС‚С‡РёРє РІ РіСЂСѓРїРїРµ 1 вЂ” РџРћРЎР›Р• ConversationHandler'РѕРІ,
    # С‡С‚РѕР±С‹ РЅРµ РїРµСЂРµС…РІР°С‚С‹РІР°С‚СЊ РІРІРѕРґ РґРёР°Р»РѕРіРѕРІ (РѕРЅРё РІ РіСЂСѓРїРїРµ 0)
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE, handle_admin_text),
        group=1
    )

    app.run_polling()

if __name__ == "__main__":
    main()
