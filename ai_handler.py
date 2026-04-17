"""
ai_handler.py — Интеграция с Google Gemini AI.

Возможности:
  1. Транскрипция голосовых сообщений.
  2. Анализ намерения (intent): план / добавить событие / добавить цикличное / быстрая команда.
  3. Парсинг «быстрых команд»: "поставь башни завтра в 15:00" → создаёт событие без меню.
  4. Генерация красивого «Плана на день».

Для работы необходима переменная окружения GEMINI_API_KEY.
Получить ключ бесплатно: https://aistudio.google.com/app/apikey
"""

import os
import json
import logging
import tempfile
import httpx
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

# Дни недели для парсинга
DAY_NAMES_RU = {
    "понедельник": 0, "пн": 0,
    "вторник": 1, "вт": 1,
    "среда": 2, "среду": 2, "ср": 2,
    "четверг": 3, "чт": 3,
    "пятница": 4, "пятницу": 4, "пт": 4,
    "суббота": 5, "субботу": 5, "сб": 5,
    "воскресенье": 6, "вс": 6,
}


# ── Инициализация SDK ─────────────────────────────────────────────────────────

def _get_model(model_name: str = "gemini-1.5-flash"):
    """Возвращает инициализированную модель Gemini."""
    if not GEMINI_API_KEY:
        raise RuntimeError(
            "GEMINI_API_KEY не задан! "
            "Получить ключ бесплатно: https://aistudio.google.com/app/apikey"
        )
    import google.generativeai as genai
    genai.configure(api_key=GEMINI_API_KEY)
    return genai.GenerativeModel(model_name)


def _clean_json(raw: str) -> str:
    """Убирает ```json ... ``` обёртки из ответа Gemini."""
    raw = raw.strip()
    if raw.startswith("```"):
        parts = raw.split("```")
        raw = parts[1] if len(parts) > 1 else raw
        if raw.startswith("json"):
            raw = raw[4:]
    return raw.strip()


# ── Транскрипция голосового сообщения ────────────────────────────────────────

async def transcribe_voice(file_url: str) -> str:
    """
    Скачивает OGG-файл с серверов Telegram и транскрибирует через Gemini.
    """
    import google.generativeai as genai

    async with httpx.AsyncClient() as client:
        resp = await client.get(file_url, timeout=30)
        resp.raise_for_status()
        audio_bytes = resp.content

    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
        tmp.write(audio_bytes)
        tmp_path = tmp.name

    try:
        genai.configure(api_key=GEMINI_API_KEY)
        model = _get_model()
        audio_file = genai.upload_file(tmp_path, mime_type="audio/ogg")

        result = model.generate_content([
            audio_file,
            (
                "Это голосовое сообщение от администратора игрового Telegram-бота Kingdom Guard. "
                "Точно расшифруй его содержание на русском языке. "
                "Выведи только текст, без комментариев."
            )
        ])
        return result.text.strip()
    finally:
        os.unlink(tmp_path)


# ── Умный анализ намерения (главная функция) ─────────────────────────────────

async def analyze_intent(text: str, today_str: str = None) -> dict:
    """
    Анализирует текст и возвращает dict.

    Возможные intent:
      - 'add_event'   → разовое событие (date, time, name)
      - 'add_cyclic'  → регулярное задание (day_of_week 0-6, start_time, end_time, name)
      - 'daily_plan'  → план на день (content, publish_time)
      - 'question'    → вопрос к боту (content)
      - 'unknown'     → непонятно

    Поля для add_event:
      name, date (ДД.ММ.ГГГГ), time (ЧЧ:ММ), notify_admins ("30,15,5")

    Поля для add_cyclic:
      name, day_of_week (0=пн … 6=вс), start_time (ЧЧ:ММ), end_time (ЧЧ:ММ)
    """
    model = _get_model()

    if not today_str:
        today_str = datetime.now().strftime("%d.%m.%Y")

    # Вычислим "завтра" для подсказки модели
    today_dt = datetime.strptime(today_str, "%d.%m.%Y")
    tomorrow_str = (today_dt + timedelta(days=1)).strftime("%d.%m.%Y")
    weekday_today = today_dt.weekday()
    day_names = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]

    prompt = f"""
Ты — умный ассистент администратора игрового клана Kingdom Guard (мобильная игра).
Сегодняшняя дата: {today_str} ({day_names[weekday_today]}).
Завтра: {tomorrow_str}.

Администратор написал/надиктовал следующее:
«{text}»

Определи ОДНО намерение (intent):

1. add_event — хочет добавить РАЗОВОЕ событие/задание (упоминает конкретную дату или "сегодня"/"завтра"/"послезавтра" + время).
2. add_cyclic — хочет добавить РЕГУЛЯРНОЕ задание (упоминает день недели + время, без конкретной даты).
3. daily_plan — диктует или пишет план на день для игроков (список задач, что нужно сделать).
4. question — задаёт вопрос боту или пишет что-то не относящееся к заданиям.
5. unknown — непонятно.

Правила извлечения полей:

Для intent=add_event:
  - name: название события (что нужно сделать). Используй оригинальное слово от пользователя.
  - date: дата в формате ДД.ММ.ГГГГ. "сегодня"→{today_str}, "завтра"→{tomorrow_str}, "послезавтра"→следующий день.
  - time: время в формате ЧЧ:ММ. Если не указано — "12:00".
  - notify_admins: "30,15,5" (всегда по умолчанию).
  - notify_players: "0" (по умолчанию).

Для intent=add_cyclic:
  - name: название задания.
  - day_of_week: число 0-6 (0=понедельник, 1=вторник, 2=среда, 3=четверг, 4=пятница, 5=суббота, 6=воскресенье).
  - start_time: время начала ЧЧ:ММ.
  - end_time: время окончания ЧЧ:ММ. Если не указано, добавь 2.5 часа к start_time.

Для intent=daily_plan:
  - content: красиво оформленный план с эмодзи и HTML-тегами Telegram (<b>, <i>, <code>).
  - publish_time: время публикации ЧЧ:ММ (если упомянуто, иначе "08:00").

Ответь СТРОГО в формате JSON без markdown, например:
{{"intent": "add_event", "name": "Башни", "date": "{tomorrow_str}", "time": "15:00", "notify_admins": "30,15,5", "notify_players": "0"}}
или
{{"intent": "add_cyclic", "name": "Золото", "day_of_week": 2, "start_time": "20:00", "end_time": "22:30"}}
или
{{"intent": "daily_plan", "content": "...", "publish_time": "08:00"}}
или
{{"intent": "unknown"}}
"""

    try:
        result = model.generate_content(prompt)
        raw = _clean_json(result.text)
        return json.loads(raw)
    except Exception as e:
        logger.error(f"[AI] Ошибка анализа намерения: {e}\nОтвет модели: {getattr(result, 'text', 'N/A') if 'result' in dir() else 'N/A'}")
        return {"intent": "unknown"}


# ── Генерация плана на день ───────────────────────────────────────────────────

async def generate_daily_plan(raw_text: str, chat_title: str = "альянса") -> str:
    """
    Генерирует красиво оформленный «План на день» на основе свободного текста.
    """
    model = _get_model()

    prompt = f"""
Ты — помощник администратора игрового клана в мобильной игре Kingdom Guard.
Черновик плана на день для участников альянса «{chat_title}»:

«{raw_text}»

Задача: оформи это как красивый «План на день» для Telegram.
Требования:
- Используй HTML-теги: <b>жирный</b>, <i>курсив</i>, <code>моноширинный</code>
- Добавь тематические эмодзи (⚔️ бой, 💰 ресурсы, 🛡 защита, 🏆 турнир, ⏰ время, 🔥 важно)
- Пронумеруй задачи или сделай список с буллетами
- Сохрани всё упомянутое время и задачи в точности
- Добавь заголовок с датой-плейсхолдером {{date}}
- Стиль мотивирующий и чёткий
- Только то что было в тексте, без домыслов

Верни ТОЛЬКО готовый текст для Telegram, без JSON, без комментариев.
"""

    try:
        result = model.generate_content(prompt)
        return result.text.strip()
    except Exception as e:
        logger.error(f"[AI] Ошибка генерации плана: {e}")
        return raw_text
