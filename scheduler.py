import asyncio
import logging
from datetime import datetime, timedelta

from telegram import Bot
from telegram.error import TelegramError

logger = logging.getLogger(__name__)

WARN_BEFORE_END_MINUTES = 5


class TaskScheduler:
    def __init__(self, bot: Bot, db, tz):
        self.bot = bot
        self.db = db
        self.tz = tz
        # Ключи уже отправленных уведомлений: "<chat_id>_<task_id>_<type>_<date>"
        self._sent: set = set()
        self._last_reset_day: int = -1

    async def run(self):
        logger.info("Планировщик запущен.")
        while True:
            try:
                await self._tick()
            except Exception as e:
                logger.error(f"Ошибка в планировщике: {e}")
            await asyncio.sleep(30)

    async def _tick(self):
        now = datetime.now(self.tz)
        today = now.weekday()
        today_date_str = now.strftime('%Y-%m-%d')

        # Сброс при смене дня
        if today != self._last_reset_day:
            self._sent.clear()
            self._last_reset_day = today
            logger.info(f"Новый день ({today}), счётчик уведомлений сброшен.")

        chats = self.db.get_all_chats()
        if not chats:
            return

        # Проверяем задания сегодняшнего дня
        tasks_today = self.db.get_tasks_for_day(today)

        # Также проверяем задания вчерашнего дня — вдруг они ещё идут (через полночь)
        yesterday = (today - 1) % 7
        tasks_yesterday = self.db.get_tasks_for_day(yesterday)

        for chat_id in chats:
            # Задания сегодня
            for task in tasks_today:
                await self._check_task(chat_id, task, now, is_overnight=False)

            # Задания вчера, которые заканчиваются сегодня (через полночь)
            for task in tasks_yesterday:
                if self._is_overnight(task['start_time'], task['end_time']):
                    await self._check_task(chat_id, task, now, is_overnight=True)

    async def _check_task(self, chat_id: int, task: dict, now: datetime, is_overnight: bool):
        task_id = task['id']
        hhmm = now.strftime('%H:%M')

        # Для ночных заданий (вчера→сегодня) используем другой префикс ключа
        suffix = "night" if is_overnight else "day"
        date_str = now.strftime('%Y-%m-%d')
        prefix = f"{chat_id}_{task_id}_{suffix}_{date_str}"

        start_time = task['start_time']
        end_time = task['end_time']
        overnight = self._is_overnight(start_time, end_time)

        # ── Начало (только для обычных заданий, не для ночных продолжений) ──────
        if not is_overnight:
            start_key = f"{prefix}_start"
            if hhmm == start_time and start_key not in self._sent:
                await self._send(
                    chat_id,
                    f"🟢 *Задание началось!*\n\n"
                    f"🎯 *{task['name']}*\n"
                    f"⏰ Время: `{start_time}` — `{end_time}`"
                    + (" *(до след. дня)*" if overnight else "")
                    + (f"\n📝 {task['description']}" if task['description'] else "")
                )
                self._sent.add(start_key)

        # ── Предупреждение за 5 минут до конца ───────────────────────────────────
        warn_key = f"{prefix}_warn"
        warn_time = self._subtract_minutes(end_time, WARN_BEFORE_END_MINUTES)

        # Для ночных заданий предупреждение приходит уже после полуночи
        should_warn = False
        if is_overnight:
            # Задание началось вчера, заканчивается сегодня — warn_time сегодня
            should_warn = (hhmm == warn_time)
        else:
            if overnight:
                # Задание начинается сегодня, заканчивается завтра
                # warn_time тоже будет завтра — не проверяем сегодня
                should_warn = False
            else:
                should_warn = (hhmm == warn_time)

        if should_warn and warn_key not in self._sent:
            await self._send(
                chat_id,
                f"⏳ *Осталось {WARN_BEFORE_END_MINUTES} минут!*\n\n"
                f"🎯 *{task['name']}* скоро завершается\n"
                f"⏰ Конец: `{end_time}`\n\n"
                f"Успейте выполнить задание!"
            )
            self._sent.add(warn_key)

        # ── Завершение ────────────────────────────────────────────────────────────
        end_key = f"{prefix}_end"
        should_end = False
        if is_overnight:
            should_end = (hhmm == end_time)
        else:
            if not overnight:
                should_end = (hhmm == end_time)

        if should_end and end_key not in self._sent:
            await self._send(
                chat_id,
                f"🔴 *Задание завершено!*\n\n"
                f"🎯 *{task['name']}* — время вышло.\n"
                f"📅 Следите за расписанием: /schedule"
            )
            self._sent.add(end_key)

    async def _send(self, chat_id: int, text: str):
        try:
            await self.bot.send_message(chat_id=chat_id, text=text, parse_mode='Markdown')
            logger.info(f"Отправлено в {chat_id}: {text[:60]}…")
        except TelegramError as e:
            logger.error(f"Не удалось отправить сообщение в {chat_id}: {e}")

    @staticmethod
    def _is_overnight(start_time: str, end_time: str) -> bool:
        """Возвращает True если задание заканчивается на следующий день"""
        start = datetime.strptime(start_time, '%H:%M')
        end = datetime.strptime(end_time, '%H:%M')
        return end <= start

    @staticmethod
    def _subtract_minutes(time_str: str, minutes: int) -> str:
        dt = datetime.strptime(time_str, '%H:%M') - timedelta(minutes=minutes)
        return dt.strftime('%H:%M')
