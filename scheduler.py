import asyncio
import logging
from datetime import datetime, timedelta

from telegram import Bot
from telegram.error import TelegramError
import pytz

logger = logging.getLogger(__name__)

WARN_BEFORE_END_MINUTES = 5


class TaskScheduler:
    def __init__(self, bot: Bot, db, default_tz):
        self.bot = bot
        self.db = db
        self.default_tz = default_tz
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
        chats = self.db.get_all_chats()
        if not chats:
            return

        for chat in chats:
            chat_id = chat['chat_id']
            tz_name = chat.get('timezone') or 'Europe/Moscow'
            try:
                tz = pytz.timezone(tz_name)
            except Exception:
                tz = self.default_tz

            now = datetime.now(tz)
            today = now.weekday()
            hhmm = now.strftime('%H:%M')

            # Сброс при смене дня (глобальный)
            if today != self._last_reset_day:
                self._sent.clear()
                self._last_reset_day = today

            tasks_today = self.db.get_tasks_for_day(chat_id, today)
            yesterday = (today - 1) % 7
            tasks_yesterday = self.db.get_tasks_for_day(chat_id, yesterday)

            for task in tasks_today:
                await self._check_task(chat_id, task, hhmm, is_overnight=False)

            for task in tasks_yesterday:
                if self._is_overnight(task['start_time'], task['end_time']):
                    await self._check_task(chat_id, task, hhmm, is_overnight=True)

    async def _check_task(self, chat_id, task, hhmm, is_overnight):
        task_id = task['id']
        suffix = "night" if is_overnight else "day"
        from datetime import date
        date_str = date.today().isoformat()
        prefix = f"{chat_id}_{task_id}_{suffix}_{date_str}"

        start_time = task['start_time']
        end_time = task['end_time']
        overnight = self._is_overnight(start_time, end_time)

        # Начало
        if not is_overnight:
            start_key = f"{prefix}_start"
            if hhmm == start_time and start_key not in self._sent:
                await self._send(
                    chat_id,
                    f"🟢 *Задание началось!*\n\n"
                    f"🎯 *{task['name']}*\n"
                    f"⏰ `{start_time}` — `{end_time}`"
                    + (" *(до след. дня)*" if overnight else "")
                    + (f"\n📝 {task['description']}" if task['description'] else "")
                )
                self._sent.add(start_key)

        # Предупреждение за 5 минут
        warn_key = f"{prefix}_warn"
        warn_time = self._subtract_minutes(end_time, WARN_BEFORE_END_MINUTES)
        should_warn = (hhmm == warn_time) if (is_overnight or not overnight) else False
        if should_warn and warn_key not in self._sent:
            await self._send(
                chat_id,
                f"⏳ *Осталось {WARN_BEFORE_END_MINUTES} минут!*\n\n"
                f"🎯 *{task['name']}* скоро завершается\n"
                f"⏰ Конец: `{end_time}`"
            )
            self._sent.add(warn_key)

        # Завершение
        end_key = f"{prefix}_end"
        should_end = (hhmm == end_time) if (is_overnight or not overnight) else False
        if should_end and end_key not in self._sent:
            await self._send(
                chat_id,
                f"🔴 *Задание завершено!*\n\n"
                f"🎯 *{task['name']}* — время вышло.\n"
                f"📅 /schedule"
            )
            self._sent.add(end_key)

    async def _send(self, chat_id, text):
        try:
            await self.bot.send_message(chat_id=chat_id, text=text, parse_mode='Markdown')
        except TelegramError as e:
            logger.error(f"Ошибка отправки в {chat_id}: {e}")

    @staticmethod
    def _is_overnight(start: str, end: str) -> bool:
        return end <= start

    @staticmethod
    def _subtract_minutes(time_str: str, minutes: int) -> str:
        dt = datetime.strptime(time_str, '%H:%M') - timedelta(minutes=minutes)
        return dt.strftime('%H:%M')
