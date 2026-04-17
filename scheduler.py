import asyncio
import logging
from datetime import datetime, timedelta
import pytz

from database import Database
from config import TIMEZONE

logger = logging.getLogger(__name__)
db = Database()

class TaskScheduler:
    def __init__(self, bot):
        self.bot = bot
        self.check_interval = 30 # seconds

    async def run(self):
        logger.info("Scheduler started.")
        while True:
            try:
                await self._check_tasks()
            except Exception as e:
                logger.error(f"Error in scheduler: {e}")
            await asyncio.sleep(self.check_interval)

    async def _check_tasks(self):
        chats = db.get_all_chats()
        for chat in chats:
            chat_id = chat['chat_id']
            tz_str = chat.get('timezone') or 'Europe/Moscow'
            try:
                tz = pytz.timezone(tz_str)
            except:
                tz = pytz.timezone('Europe/Moscow')
            
            now = datetime.now(tz)
            
            await self._check_cyclic_tasks(chat_id, now)
            await self._check_event_tasks(chat_id, now)
            await self._check_oe_tasks(chat_id, now)

    async def _check_cyclic_tasks(self, chat_id, now):
        weekday = now.weekday()
        tasks = db.get_cyclic_tasks_for_day(chat_id, weekday)
        
        for task in tasks:
            # Парсим время
            try:
                start_h, start_m = map(int, task['start_time'].split(':'))
                end_h, end_m = map(int, task['end_time'].split(':'))
                
                # Формируем полные даты старта и конца на сегодня
                start_dt = now.replace(hour=start_h, minute=start_m, second=0, microsecond=0)
                end_dt = now.replace(hour=end_h, minute=end_m, second=0, microsecond=0)
                
                # Если конец меньше старта (например 23:00 - 02:00), то конец будет завтра
                if end_dt <= start_dt:
                    end_dt += timedelta(days=1)
                
                # Здесь можно добавить логику уведомлений за 30, 15, 5 мин до КОНЦА (чтобы ставить новое)
                # или до СТАРТА текущего. По тз: "уведомление администраторам что заканчивается задание"
                minutes_to_end = (end_dt - now).total_seconds() / 60.0
                
                # Уведомления админам
                await self._notify_admins_for_cyclic(chat_id, task, minutes_to_end, now)
                
            except Exception as e:
                logger.error(f"Error parsing task {task['id']}: {e}")

    async def _notify_admins_for_cyclic(self, chat_id, task, minutes_to_end, now):
        thresholds = [30, 15, 5]
        admins = db.get_all_group_admins()
        
        for thresh in thresholds:
            if thresh - 0.5 <= minutes_to_end <= thresh + 0.5:
                trigger_time = now.strftime("%Y-%m-%d %H") + f":{thresh}"
                existing = db.get_pending_confirmations_for_task('cyclic', task['id'], trigger_time)
                if not existing:
                    conf_id = db.add_confirmation('cyclic', task['id'], chat_id, trigger_time)
                    msg = f"⚠️ Внимание! Задание <b>{task['name']}</b> заканчивается через {thresh} минут!\nПора ставить следующее."
                    
                    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                    from telegram.constants import ParseMode
                    
                    for admin in admins:
                        active = db.get_admin_active_chat(admin['user_id'])
                        if active == chat_id:
                            kb = []
                            # Показываем кнопку "Взять в работу" только на последнем уведомлении (5 минут)
                            # или можно показывать всегда, чтобы они могли взять заранее.
                            # Сделаем всегда, так будет удобнее.
                            kb = [[InlineKeyboardButton("✅ Я принял(а), готов ставить", callback_data=f"admin_take|{conf_id}")]]
                            try:
                                await self.bot.send_message(
                                    chat_id=admin['user_id'],
                                    text=msg,
                                    parse_mode=ParseMode.HTML,
                                    reply_markup=InlineKeyboardMarkup(kb) if kb else None
                                )
                            except:
                                pass

    async def _check_event_tasks(self, chat_id, now):
        events = db.get_event_tasks_for_date(chat_id, now.strftime("%d.%m.%Y"))
        for task in events:
            try:
                h, m = map(int, task['event_time'].split(':'))
                event_dt = now.replace(hour=h, minute=m, second=0, microsecond=0)
                minutes_to_start = (event_dt - now).total_seconds() / 60.0
                
                await self._notify_admins_for_event(chat_id, task, minutes_to_start, now)
            except Exception as e:
                logger.error(f"Error parsing event {task['id']}: {e}")

    async def _notify_admins_for_event(self, chat_id, task, minutes_to_start, now):
        notify_str = str(task.get('admin_notify') or '0')
        try:
            thresholds = [int(x) for x in notify_str.split(',') if x.strip()]
        except:
            thresholds = [0]
            
        admins = db.get_all_group_admins()
        
        for thresh in thresholds:
            if thresh - 0.5 <= minutes_to_start <= thresh + 0.5:
                trigger_time = now.strftime("%Y-%m-%d %H") + f":{thresh}"
                existing = db.get_pending_confirmations_for_task('event', task['id'], trigger_time)
                if not existing:
                    conf_id = db.add_confirmation('event', task['id'], chat_id, trigger_time)
                    if thresh > 0:
                        msg = f"🔥 Событие <b>{task['name']}</b> начнется через {thresh} минут!\nАдминистраторы, пора готовиться."
                    else:
                        msg = f"🔥 Событие <b>{task['name']}</b> должно начаться ПРЯМО СЕЙЧАС!\nПодтвердите запуск."
                    
                    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                    from telegram.constants import ParseMode
                    
                    kb = [[InlineKeyboardButton("✅ Я принял(а), готов ставить", callback_data=f"admin_take|{conf_id}")]]
                    
                    for admin in admins:
                        active = db.get_admin_active_chat(admin['user_id'])
                        if active == chat_id:
                            try:
                                await self.bot.send_message(
                                    chat_id=admin['user_id'],
                                    text=msg,
                                    parse_mode=ParseMode.HTML,
                                    reply_markup=InlineKeyboardMarkup(kb)
                                )
                            except:
                                pass

    async def _check_oe_tasks(self, chat_id, now):
        if db.is_oe_paused(chat_id):
            return
            
        today_str = now.strftime("%d.%m.%Y")
        tasks = db.get_oe_tasks_for_date(chat_id, today_str)
        
        for task in tasks:
            if task['status'] == 'completed' or task['status'] == 'skipped':
                continue
            
            try:
                start_h, start_m = map(int, task['start_time'].split(':'))
                end_h, end_m = map(int, task['end_time'].split(':'))
                
                # Дата старта — это дата задачи (сегодня)
                start_dt = now.replace(hour=start_h, minute=start_m, second=0, microsecond=0)
                end_dt = now.replace(hour=end_h, minute=end_m, second=0, microsecond=0)
                
                if end_dt <= start_dt:
                    end_dt += timedelta(days=1)
                
                # Уведомления перед СТАРТОМ задачи (чтобы админ ее установил)
                minutes_to_start = (start_dt - now).total_seconds() / 60.0
                await self._notify_admins_for_oe(chat_id, task, minutes_to_start, now)
                
            except Exception as e:
                logger.error(f"Error parsing OE task {task['id']}: {e}")

    async def _notify_admins_for_oe(self, chat_id, task, minutes_to_start, now):
        thresholds = [30, 15, 5]
        admins = db.get_all_group_admins()
        
        for thresh in thresholds:
            if thresh - 0.5 <= minutes_to_start <= thresh + 0.5:
                trigger_time = now.strftime("%Y-%m-%d %H") + f":{thresh}"
                existing = db.get_pending_confirmations_for_task('oe', task['id'], trigger_time)
                if not existing:
                    conf_id = db.add_confirmation('oe', task['id'], chat_id, trigger_time)
                    msg = f"🛡 <b>Огненная Экспедиция!</b>\nЗадание <b>{task['name']}</b> (на <code>{task['start_time']}</code>) начинается через {thresh} минут!\nПора заходить в игру."
                    
                    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                    from telegram.constants import ParseMode
                    
                    kb = [[InlineKeyboardButton("✅ Я принял(а), готов ставить", callback_data=f"admin_take|{conf_id}")]]
                    
                    for admin in admins:
                        active = db.get_admin_active_chat(admin['user_id'])
                        if active == chat_id:
                            try:
                                await self.bot.send_message(
                                    chat_id=admin['user_id'],
                                    text=msg,
                                    parse_mode=ParseMode.HTML,
                                    reply_markup=InlineKeyboardMarkup(kb)
                                )
                            except:
                                pass
