import logging
from datetime import datetime, timedelta
import pytz

from database import Database
from config import TIMEZONE, SUPERADMIN_IDS

logger = logging.getLogger(__name__)
db = Database()


class TaskScheduler:
    """
    Планировщик задач. Запускается через PTB JobQueue каждые 30 секунд.
    Не использует asyncio.create_task / бесконечные циклы — это безопасно
    для python-telegram-bot v20+.
    """

    def __init__(self, bot):
        self.bot = bot
        self.db = db

    # ── Основная точка входа (вызывается из job_queue) ───────────────────────

    async def _check_tasks(self):
        """Проверяем все чаты, все типы задач."""
        chats = db.get_all_chats()
        for chat in chats:
            chat_id = chat['chat_id']
            tz_str = chat.get('timezone') or 'Europe/Moscow'
            try:
                tz = pytz.timezone(tz_str)
            except Exception:
                tz = pytz.timezone('Europe/Moscow')

            now = datetime.now(tz)

            await self._check_cyclic_tasks(chat_id, now)
            await self._check_event_tasks(chat_id, now)
            await self._check_oe_tasks(chat_id, now)
            await self._check_daily_todos(chat_id, now, chat)

    # ── Цикличные задания ────────────────────────────────────────────────────

    async def _check_cyclic_tasks(self, chat_id, now):
        weekday = now.weekday()
        tasks = db.get_cyclic_tasks_for_day(chat_id, weekday)

        for task in tasks:
            try:
                start_h, start_m = map(int, task['start_time'].split(':'))
                end_h, end_m = map(int, task['end_time'].split(':'))

                start_dt = now.replace(hour=start_h, minute=start_m, second=0, microsecond=0)
                end_dt   = now.replace(hour=end_h,   minute=end_m,   second=0, microsecond=0)

                if end_dt <= start_dt:
                    end_dt += timedelta(days=1)

                minutes_to_end = (end_dt - now).total_seconds() / 60.0
                await self._notify_admins_for_cyclic(chat_id, task, minutes_to_end, now)

            except Exception as e:
                logger.error(f"[Cyclic] Ошибка задания {task.get('id')}: {e}")

    async def _notify_admins_for_cyclic(self, chat_id, task, minutes_to_end, now):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        from telegram.constants import ParseMode

        thresholds = [30, 15, 5]
        admins = db.get_all_group_admins()

        for thresh in thresholds:
            if thresh - 0.5 <= minutes_to_end <= thresh + 0.5:
                trigger_key = now.strftime("%Y-%m-%d ") + f"cyclic_{task['id']}_{thresh}"
                if db.get_pending_confirmations_for_task('cyclic', task['id'], trigger_key):
                    continue

                conf_id = db.add_confirmation('cyclic', task['id'], chat_id, trigger_key)
                msg = (
                    f"⚠️ Внимание! Задание <b>{task['name']}</b> заканчивается через {thresh} мин!\n"
                    f"Пора ставить следующее."
                )
                kb = [[InlineKeyboardButton("✅ Я принял(а), готов ставить", callback_data=f"admin_take|{conf_id}")]]

                for admin in admins:
                    if db.get_admin_active_chat(admin['user_id']) == chat_id:
                        try:
                            await self.bot.send_message(
                                chat_id=admin['user_id'],
                                text=msg,
                                parse_mode=ParseMode.HTML,
                                reply_markup=InlineKeyboardMarkup(kb)
                            )
                        except Exception as e:
                            logger.warning(f"[Cyclic] Не отправить уведомление адм {admin['user_id']}: {e}")
                            self.db.log_system_event(chat_id, admin['user_id'], 'notify_fail', e)

    # ── Разовые события ──────────────────────────────────────────────────────

    async def _check_event_tasks(self, chat_id, now):
        events = db.get_event_tasks_for_date(chat_id, now.strftime("%d.%m.%Y"))
        for task in events:
            try:
                h, m = map(int, task['event_time'].split(':'))
                event_dt = now.replace(hour=h, minute=m, second=0, microsecond=0)
                minutes_to_start = (event_dt - now).total_seconds() / 60.0
                await self._notify_admins_for_event(chat_id, task, minutes_to_start, now)
            except Exception as e:
                logger.error(f"[Event] Ошибка события {task.get('id')}: {e}")

    async def _notify_admins_for_event(self, chat_id, task, minutes_to_start, now):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        from telegram.constants import ParseMode

        notify_str = str(task.get('admin_notify_minutes') or task.get('admin_notify') or '0')
        try:
            thresholds = [int(x) for x in notify_str.split(',') if x.strip()]
        except Exception:
            thresholds = [0]

        admins = db.get_all_group_admins()

        for thresh in thresholds:
            if thresh - 0.5 <= minutes_to_start <= thresh + 0.5:
                trigger_key = now.strftime("%Y-%m-%d ") + f"event_{task['id']}_{thresh}"
                if db.get_pending_confirmations_for_task('event', task['id'], trigger_key):
                    continue

                conf_id = db.add_confirmation('event', task['id'], chat_id, trigger_key)
                if thresh > 0:
                    msg = f"🔥 Событие <b>{task['name']}</b> начнётся через {thresh} минут!\nАдминистраторы, пора готовиться."
                else:
                    msg = f"🔥 Событие <b>{task['name']}</b> начинается ПРЯМО СЕЙЧАС!\nПодтвердите запуск."

                kb = [[InlineKeyboardButton("✅ Я принял(а), готов ставить", callback_data=f"admin_take|{conf_id}")]]

                for admin in admins:
                    if db.get_admin_active_chat(admin['user_id']) == chat_id:
                        try:
                            await self.bot.send_message(
                                chat_id=admin['user_id'],
                                text=msg,
                                parse_mode=ParseMode.HTML,
                                reply_markup=InlineKeyboardMarkup(kb)
                            )
                        except Exception as e:
                            logger.warning(f"[Event] Не отправить уведомление адм {admin['user_id']}: {e}")
                            self.db.log_system_event(chat_id, admin['user_id'], 'notify_fail', e)

    # ── Огненная Экспедиция ──────────────────────────────────────────────────

    async def _check_oe_tasks(self, chat_id, now):
        if db.is_oe_paused(chat_id):
            return

        today_str = now.strftime("%d.%m.%Y")
        tasks = db.get_oe_tasks_for_date(chat_id, today_str)

        for task in tasks:
            if task['status'] in ('completed', 'skipped'):
                continue

            try:
                start_h, start_m = map(int, task['start_time'].split(':'))
                start_dt = now.replace(hour=start_h, minute=start_m, second=0, microsecond=0)
                minutes_to_start = (start_dt - now).total_seconds() / 60.0
                await self._notify_admins_for_oe(chat_id, task, minutes_to_start, now)
            except Exception as e:
                logger.error(f"[OE] Ошибка задания OE {task.get('id')}: {e}")

    async def _notify_admins_for_oe(self, chat_id, task, minutes_to_start, now):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        from telegram.constants import ParseMode

        thresholds = [30, 15, 5]
        admins = db.get_all_group_admins()

        for thresh in thresholds:
            if thresh - 0.5 <= minutes_to_start <= thresh + 0.5:
                trigger_key = now.strftime("%Y-%m-%d ") + f"oe_{task['id']}_{thresh}"
                if db.get_pending_confirmations_for_task('oe', task['id'], trigger_key):
                    continue

                conf_id = db.add_confirmation('oe', task['id'], chat_id, trigger_key)
                msg = (
                    f"🛡 <b>Огненная Экспедиция!</b>\n"
                    f"Задание <b>{task['name']}</b> (старт в <code>{task['start_time']}</code>) "
                    f"начнётся через {thresh} мин!\n"
                    f"Пора заходить в игру и ставить задание."
                )
                kb = [[InlineKeyboardButton("✅ Я принял(а), готов ставить", callback_data=f"admin_take|{conf_id}")]]

                for admin in admins:
                    if db.get_admin_active_chat(admin['user_id']) == chat_id:
                        try:
                            await self.bot.send_message(
                                chat_id=admin['user_id'],
                                text=msg,
                                parse_mode=ParseMode.HTML,
                                reply_markup=InlineKeyboardMarkup(kb)
                            )
                            logger.info(
                                f"[OE] Уведомление за {thresh} мин отправлено адм {admin['user_id']} "
                                f"по заданию '{task['name']}' (chat={chat_id})"
                            )
                        except Exception as e:
                            logger.warning(f"[OE] Не отправить уведомление адм {admin['user_id']}: {e}")
                            self.db.log_system_event(chat_id, admin['user_id'], 'notify_fail', e)

    # ── Планы на день (daily_todos) ──────────────────────────────────────────

    async def _check_daily_todos(self, chat_id, now, chat_row):
        """
        Проверяем неопубликованные планы на день и публикуем их в нужное время.
        """
        from telegram.constants import ParseMode

        todos = db.get_pending_todos()
        for todo in todos:
            if todo['chat_id'] != chat_id:
                continue

            try:
                h, m = map(int, todo['publish_time'].split(':'))
                publish_dt = now.replace(hour=h, minute=m, second=0, microsecond=0)
                # Публикуем, если время подошло (с допуском 1 минута)
                delta = (now - publish_dt).total_seconds()
                if not (0 <= delta <= 90):
                    continue

                # Выбираем нужный топик (публикуем в основной чат / топик ОЭ)
                thread_id = chat_row.get('cyclic_thread_id')

                await self.bot.send_message(
                    chat_id=chat_id,
                    text=f"📋 <b>ПЛАН НА ДЕНЬ</b>\n\n{todo['content']}",
                    parse_mode=ParseMode.HTML,
                    message_thread_id=thread_id
                )
                db.mark_todo_published(todo['id'])
                logger.info(f"[ToDo] План на день #{todo['id']} опубликован в чат {chat_id}")

            except Exception as e:
                logger.error(f"[ToDo] Ошибка публикации плана #{todo.get('id')}: {e}")

    async def run_ai_supervisor(self):
        """AI-Супервизор анализирует состояние системы и сообщает админам об ошибках."""
        recent_fails = self.db.get_recent_logs(20)
        if not recent_fails:
            return

        # Анализируем ошибки через AI
        from ai_handler import get_ai_diagnostics
        report = await get_ai_diagnostics(recent_fails)
        
        if report and "ВСЁ ХОРОШО" not in report.upper():
            # Отправляем супер-админам или всем админам группы
            for admin_id in SUPERADMIN_IDS:
                try:
                    await self.bot.send_message(
                        chat_id=admin_id,
                        text=f"🤖 <b>AI-Супервизор: Обнаружены проблемы</b>\n\n{report}",
                        parse_mode=ParseMode.HTML
                    )
                except:
                    pass
            # Очищаем логи после успешного анализа (опционально)
            self.db.clear_old_logs(0) 
