import logging
from datetime import datetime, timedelta
import pytz

from telegram.error import Forbidden

from database import Database
from config import TIMEZONE, SUPERADMIN_IDS

logger = logging.getLogger(__name__)
db = Database()


def _parse_minutes_csv(raw) -> list:
    """Парсит CSV-строку минут вида '30,15,5' в список int. Пустое/None → []."""
    if raw is None:
        return []
    s = str(raw).strip()
    if not s:
        return []
    out = []
    for part in s.split(','):
        p = part.strip()
        if not p:
            continue
        try:
            out.append(int(p))
        except ValueError:
            continue
    return out


class TaskScheduler:
    """
    Планировщик задач. Запускается через PTB JobQueue каждые 30 секунд.
    Не использует asyncio.create_task / бесконечные циклы — это безопасно
    для python-telegram-bot v20+.
    """

    def __init__(self, bot):
        self.bot = bot
        self.db = db

    async def _handle_admin_blocked(self, admin: dict, source: str):
        """Юзер заблокировал бота. Выключаем ему уведомления.
        Один раз сообщаем супер-админу и больше не тревожим."""
        from telegram.constants import ParseMode
        uid = admin.get('user_id')
        try:
            db.set_admin_notify(uid, False)
        except Exception:
            pass
        try:
            already = db.is_admin_block_notified(uid)
        except Exception:
            already = True  # если флаг недоступен — лучше промолчать чем спамить
        if already:
            return
        name = admin.get('full_name') or admin.get('username') or str(uid)
        text = (
            f"ℹ️ <b>Админ отключился от бота</b>\n\n"
            f"Пользователь <b>{name}</b> (id <code>{uid}</code>) заблокировал бота "
            f"(источник: {source}). Уведомления ему отключены, больше не будут приходить.\n"
            f"Если захочет вернуться — нажмёт /start или /notify_on в ЛС."
        )
        for sa in SUPERADMIN_IDS:
            try:
                await self.bot.send_message(chat_id=sa, text=text, parse_mode=ParseMode.HTML)
            except Exception:
                pass
        try:
            db.set_admin_block_notified(uid, True)
        except Exception:
            pass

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

            await self._check_cyclic_tasks(chat_id, now, chat)
            await self._check_event_tasks(chat_id, now, chat)
            await self._check_oe_tasks(chat_id, now, chat)
            await self._check_daily_todos(chat_id, now, chat)

    # ── Цикличные задания ────────────────────────────────────────────────────

    async def _check_cyclic_tasks(self, chat_id, now, chat_row):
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

                minutes_to_end   = (end_dt   - now).total_seconds() / 60.0
                minutes_to_start = (start_dt - now).total_seconds() / 60.0

                # Админы — за N минут до КОНЦА (подготовить следующее задание)
                await self._notify_admins_for_cyclic(chat_id, task, minutes_to_end, now, chat_row)
                # Игроки — за N минут до СТАРТА (автоматический пост в группу)
                await self._notify_players_for_task(
                    chat_id, task, minutes_to_start, now, chat_row,
                    task_type='cyclic',
                    start_time_str=task['start_time'],
                    thread_key='cyclic_thread_id',
                )

            except Exception as e:
                logger.error(f"[Cyclic] Ошибка задания {task.get('id')}: {e}")

    async def _notify_admins_for_cyclic(self, chat_id, task, minutes_to_end, now, chat_row=None):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        from telegram.constants import ParseMode

        # Читаем из задачи (дефолт 30,15,5)
        raw = task.get('admin_notify_minutes') or task.get('admin_notify') or '30,15,5'
        thresholds = _parse_minutes_csv(raw) or [30, 15, 5]

        admins = db.get_notify_admins()
        group_title = (chat_row or {}).get('chat_title') or f"чат {chat_id}"

        for thresh in thresholds:
            if thresh - 0.5 <= minutes_to_end <= thresh + 0.5:
                trigger_key = now.strftime("%Y-%m-%d ") + f"cyclic_{task['id']}_{thresh}"
                if db.get_pending_confirmations_for_task('cyclic', task['id'], trigger_key):
                    continue

                conf_id = db.add_confirmation('cyclic', task['id'], chat_id, trigger_key)
                msg = (
                    f"🏠 Группа: <b>{group_title}</b>\n"
                    f"⚠️ Задание <b>{task['name']}</b> заканчивается через {thresh} мин!\n"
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
                        except Forbidden:
                            logger.info(f"[Cyclic] адм {admin['user_id']} блокнул бота — отключаю уведомления")
                            await self._handle_admin_blocked(admin, 'Cyclic')
                        except Exception as e:
                            logger.warning(f"[Cyclic] Не отправить уведомление адм {admin['user_id']}: {e}")
                            self.db.log_system_event(chat_id, admin['user_id'], 'notify_fail', e)

    # ── Разовые события ──────────────────────────────────────────────────────

    async def _check_event_tasks(self, chat_id, now, chat_row):
        events = db.get_event_tasks_for_date(chat_id, now.strftime("%d.%m.%Y"))
        for task in events:
            try:
                h, m = map(int, task['event_time'].split(':'))
                event_dt = now.replace(hour=h, minute=m, second=0, microsecond=0)
                minutes_to_start = (event_dt - now).total_seconds() / 60.0
                # Админы — DM с кнопкой «Я принял»
                await self._notify_admins_for_event(chat_id, task, minutes_to_start, now, chat_row)
                # Игроки — автопост в группу
                await self._notify_players_for_task(
                    chat_id, task, minutes_to_start, now, chat_row,
                    task_type='event',
                    start_time_str=task.get('event_time', ''),
                    thread_key='event_thread_id',
                )
            except Exception as e:
                logger.error(f"[Event] Ошибка события {task.get('id')}: {e}")

    async def _notify_admins_for_event(self, chat_id, task, minutes_to_start, now, chat_row=None):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        from telegram.constants import ParseMode

        raw = task.get('admin_notify_minutes') or task.get('admin_notify') or '0'
        thresholds = _parse_minutes_csv(raw) or [0]

        admins = db.get_notify_admins()
        group_title = (chat_row or {}).get('chat_title') or f"чат {chat_id}"

        for thresh in thresholds:
            if thresh - 0.5 <= minutes_to_start <= thresh + 0.5:
                trigger_key = now.strftime("%Y-%m-%d ") + f"event_{task['id']}_{thresh}"
                if db.get_pending_confirmations_for_task('event', task['id'], trigger_key):
                    continue

                conf_id = db.add_confirmation('event', task['id'], chat_id, trigger_key)
                prefix = f"🏠 Группа: <b>{group_title}</b>\n"
                if thresh > 0:
                    msg = prefix + f"🔥 Событие <b>{task['name']}</b> начнётся через {thresh} минут!\nАдминистраторы, пора готовиться."
                else:
                    msg = prefix + f"🔥 Событие <b>{task['name']}</b> начинается ПРЯМО СЕЙЧАС!\nПодтвердите запуск."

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
                        except Forbidden:
                            logger.info(f"[Event] адм {admin['user_id']} блокнул бота — отключаю уведомления")
                            await self._handle_admin_blocked(admin, 'Event')
                        except Exception as e:
                            logger.warning(f"[Event] Не отправить уведомление адм {admin['user_id']}: {e}")
                            self.db.log_system_event(chat_id, admin['user_id'], 'notify_fail', e)

    # ── Огненная Экспедиция ──────────────────────────────────────────────────

    async def _check_oe_tasks(self, chat_id, now, chat_row):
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
                # Админы — DM с кнопкой
                await self._notify_admins_for_oe(chat_id, task, minutes_to_start, now, chat_row)
                # Игроки — автопост в OE-топик
                await self._notify_players_for_task(
                    chat_id, task, minutes_to_start, now, chat_row,
                    task_type='oe',
                    start_time_str=task.get('start_time', ''),
                    thread_key='cyclic_thread_id',  # топик, заданный /set_oe_topic
                )
            except Exception as e:
                logger.error(f"[OE] Ошибка задания OE {task.get('id')}: {e}")

    async def _notify_admins_for_oe(self, chat_id, task, minutes_to_start, now, chat_row=None):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        from telegram.constants import ParseMode

        raw = task.get('admin_notify_minutes') or task.get('admin_notify') or '30,15,5'
        thresholds = _parse_minutes_csv(raw) or [30, 15, 5]
        # Кнопка «Я принял» — только на последнем (минимальном) пороге; ранние — просто инфо
        confirm_thresh = min(thresholds) if thresholds else None

        admins = db.get_notify_admins()
        group_title = (chat_row or {}).get('chat_title') or f"чат {chat_id}"

        for thresh in thresholds:
            if thresh - 0.5 <= minutes_to_start <= thresh + 0.5:
                trigger_key = now.strftime("%Y-%m-%d ") + f"oe_{task['id']}_{thresh}"
                if db.get_pending_confirmations_for_task('oe', task['id'], trigger_key):
                    continue

                is_confirm = (thresh == confirm_thresh)
                # Всегда создаём запись — для дедупа. Кнопка показывается только если is_confirm.
                conf_id = db.add_confirmation('oe', task['id'], chat_id, trigger_key)
                msg = (
                    f"🏠 Группа: <b>{group_title}</b>\n"
                    f"🛡 <b>Огненная Экспедиция!</b>\n"
                    f"Задание <b>{task['name']}</b> (старт в <code>{task['start_time']}</code>) "
                    f"начнётся через {thresh} мин!\n"
                    + ("Пора заходить в игру и ставить задание." if is_confirm else "Напоминание, готовимся.")
                )
                markup = None
                if is_confirm:
                    kb = [[InlineKeyboardButton("✅ Я принял(а), готов ставить", callback_data=f"admin_take|{conf_id}")]]
                    markup = InlineKeyboardMarkup(kb)

                for admin in admins:
                    if db.get_admin_active_chat(admin['user_id']) == chat_id:
                        try:
                            await self.bot.send_message(
                                chat_id=admin['user_id'],
                                text=msg,
                                parse_mode=ParseMode.HTML,
                                reply_markup=markup
                            )
                            logger.info(
                                f"[OE] Уведомление за {thresh} мин отправлено адм {admin['user_id']} "
                                f"по заданию '{task['name']}' (chat={chat_id}, button={is_confirm})"
                            )
                        except Forbidden:
                            logger.info(f"[OE] адм {admin['user_id']} блокнул бота — отключаю уведомления")
                            await self._handle_admin_blocked(admin, 'OE')
                        except Exception as e:
                            logger.warning(f"[OE] Не отправить уведомление адм {admin['user_id']}: {e}")
                            self.db.log_system_event(chat_id, admin['user_id'], 'notify_fail', e)

    # ── Игроки: автопост в группу ────────────────────────────────────────────

    async def _notify_players_for_task(self, chat_id, task, minutes_to_start, now, chat_row,
                                       task_type: str, start_time_str: str, thread_key):
        """
        Автоматические push-уведомления игрокам в группу (без подтверждения админа).
        Срабатывает за `player_notify_minutes` минут до старта задачи.
        Игнорирует задачи с пустым или нулевым player_notify_minutes.
        """
        from telegram.constants import ParseMode

        raw = task.get('player_notify_minutes') or task.get('player_notify') or ''
        thresholds = _parse_minutes_csv(raw)
        if not thresholds:
            return

        thread_id = None
        if thread_key and chat_row:
            thread_id = chat_row.get(thread_key)

        emoji = {'cyclic': '⚔️', 'event': '🔥', 'oe': '🛡'}.get(task_type, '📣')

        for thresh in thresholds:
            if not (thresh - 0.5 <= minutes_to_start <= thresh + 0.5):
                continue

            trigger_key = now.strftime("%Y-%m-%d ") + f"players_{task_type}_{task['id']}_{thresh}"
            # Переиспользуем pending_confirmations для дедупа
            if db.get_pending_confirmations_for_task(f'players_{task_type}', task['id'], trigger_key):
                continue
            try:
                db.add_confirmation(f'players_{task_type}', task['id'], chat_id, trigger_key)
            except Exception as e:
                logger.warning(f"[Players] add_confirmation dedup: {e}")

            if thresh > 0:
                msg = (
                    f"{emoji} <b>{task.get('name', 'Задание')}</b>\n"
                    f"⏰ Старт через <b>{thresh} мин</b> (в <code>{start_time_str}</code>).\n"
                    f"Готовимся, собираемся!"
                )
            else:
                msg = (
                    f"{emoji} <b>{task.get('name', 'Задание')}</b>\n"
                    f"🚀 Начинаем ПРЯМО СЕЙЧАС!"
                )

            try:
                kwargs = dict(chat_id=chat_id, text=msg, parse_mode=ParseMode.HTML)
                if thread_id:
                    kwargs['message_thread_id'] = thread_id
                await self.bot.send_message(**kwargs)
                logger.info(
                    f"[Players] {task_type} #{task['id']} '{task.get('name')}' — "
                    f"автопост в чат {chat_id} за {thresh} мин"
                )
            except Exception as e:
                logger.warning(f"[Players] не опубликовать в чат {chat_id}: {e}")
                try:
                    self.db.log_system_event(chat_id, None, 'players_notify_fail', e)
                except Exception:
                    pass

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
        """AI-Супервизор анализирует состояние системы и сообщает админам об ошибках.
        Кулдаун 1 час — чтобы не спамить при одной и той же волне ошибок."""
        # Кулдаун: не чаще одного раза в час
        try:
            last_str = self.db.get_supervisor_last_notified()
            if last_str:
                last_dt = datetime.fromisoformat(last_str)
                tz = pytz.timezone('Europe/Moscow')
                if last_dt.tzinfo is None:
                    last_dt = tz.localize(last_dt)
                if datetime.now(tz) - last_dt < timedelta(hours=1):
                    return
        except Exception:
            pass

        recent_fails = self.db.get_recent_logs(20)
        if not recent_fails:
            return

        # Анализируем ошибки через AI
        from ai_handler import get_ai_diagnostics
        from telegram.constants import ParseMode
        report = await get_ai_diagnostics(recent_fails)

        if report and "ВСЁ ХОРОШО" not in report.upper():
            # Отправляем супер-админам
            for admin_id in SUPERADMIN_IDS:
                try:
                    await self.bot.send_message(
                        chat_id=admin_id,
                        text=f"🤖 <b>AI-Супервизор: Обнаружены проблемы</b>\n\n{report}",
                        parse_mode=ParseMode.HTML
                    )
                except Exception:
                    pass
            # Запоминаем время отправки, чтобы не спамить
            try:
                tz = pytz.timezone('Europe/Moscow')
                self.db.set_supervisor_last_notified(datetime.now(tz).isoformat())
            except Exception as e:
                logger.warning(f"[Supervisor] set_supervisor_last_notified failed: {e}")
            # Чистим отправленные логи чтобы следующий запуск не видел те же ошибки
            try:
                self.db.clear_old_logs(0)
            except Exception as e:
                logger.warning(f"[Supervisor] clear_old_logs failed: {e}")
