import asyncio
import logging
from datetime import datetime, timedelta

from telegram import Bot
from telegram.error import TelegramError

logger = logging.getLogger(__name__)

# За сколько минут предупреждать о скором конце задания
WARN_BEFORE_END_MINUTES = 5


class TaskScheduler:
    def __init__(self, bot: Bot, db, tz):
        self.bot = bot
        self.db = db
        self.tz = tz
        # Ключи уже отправленных уведомлений: "<chat_id>_<task_id>_<type>"
        self._sent: set = set()
        self._last_reset_day: int = -1

    async def run(self):
        """Главный цикл — проверяем расписание каждые 30 секунд."""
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
        hhmm = now.strftime('%H:%M')

        # Сброс при смене дня
        if today != self._last_reset_day:
            self._sent.clear()
            self._last_reset_day = today
            logger.info(f"Новый день ({today}), счётчик уведомлений сброшен.")

        chats = self.db.get_all_chats()
        if not chats:
            return  # ни одна группа не зарегистрирована

        tasks = self.db.get_tasks_for_day(today)

        for chat_id in chats:
            for task in tasks:
                task_id = task['id']
                prefix = f"{chat_id}_{task_id}"

                # ── Начало ────────────────────────────────────────────────────
                start_key = f"{prefix}_start"
                if hhmm == task['start_time'] and start_key not in self._sent:
                    await self._send(
                        chat_id,
                        f"🟢 *Задание началось!*\n\n"
                        f"🎯 *{task['name']}*\n"
                        f"⏰ Время: `{task['start_time']}` — `{task['end_time']}`"
                        + (f"\n📝 {task['description']}" if task['description'] else "")
                    )
                    self._sent.add(start_key)

                # ── Предупреждение за 5 минут до конца ───────────────────────
                warn_key = f"{prefix}_warn"
                warn_time = self._subtract_minutes(task['end_time'], WARN_BEFORE_END_MINUTES)
                if hhmm == warn_time and warn_key not in self._sent:
                    await self._send(
                        chat_id,
                        f"⏳ *Осталось {WARN_BEFORE_END_MINUTES} минут!*\n\n"
                        f"🎯 *{task['name']}* скоро завершается\n"
                        f"⏰ Конец: `{task['end_time']}`\n\n"
                        f"Успейте выполнить задание!"
                    )
                    self._sent.add(warn_key)

                # ── Завершение ────────────────────────────────────────────────
                end_key = f"{prefix}_end"
                if hhmm == task['end_time'] and end_key not in self._sent:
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
    def _subtract_minutes(time_str: str, minutes: int) -> str:
        """'20:00', 30 → '19:30'"""
        dt = datetime.strptime(time_str, '%H:%M') - timedelta(minutes=minutes)
        return dt.strftime('%H:%M')
