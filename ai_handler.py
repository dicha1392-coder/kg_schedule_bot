"""
ai_handler.py — Интеграция с Google Gemini AI через REST API.

Использует прямые HTTP-запросы (без SDK) — работает с любым форматом API-ключа.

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
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_MODEL = "gemini-1.5-flash"


def _check_key():
    if not GEMINI_API_KEY:
        raise RuntimeError(
            "GEMINI_API_KEY не задан! "
            "Получить бесплатно: https://aistudio.google.com/app/apikey"
        )


def _clean_json(raw: str) -> str:
    """Убирает ```json ... ``` обёртки из ответа модели."""
    raw = raw.strip()
    if raw.startswith("```"):
        parts = raw.split("```")
        raw = parts[1] if len(parts) > 1 else raw
        if raw.lower().startswith("json"):
            raw = raw[4:]
    return raw.strip()


# ── Базовый запрос к Gemini REST API ─────────────────────────────────────────

async def _gemini_text(prompt: str) -> str:
    """Отправляет текстовый промпт в Gemini и возвращает ответ."""
    _check_key()
    url = f"{GEMINI_BASE_URL}/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": 2048}
    }
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()

    candidates = data.get("candidates", [])
    if not candidates:
        raise RuntimeError(f"Пустой ответ от Gemini: {data}")
    return candidates[0]["content"]["parts"][0]["text"]


async def _gemini_audio(audio_bytes: bytes, mime_type: str = "audio/ogg") -> str:
    """Отправляет аудио в Gemini и возвращает транскрипцию."""
    _check_key()
    import base64

    url = f"{GEMINI_BASE_URL}/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    audio_b64 = base64.b64encode(audio_bytes).decode("utf-8")
    payload = {
        "contents": [{
            "parts": [
                {
                    "inline_data": {
                        "mime_type": mime_type,
                        "data": audio_b64
                    }
                },
                {
                    "text": (
                        "Это голосовое сообщение от администратора игрового Telegram-бота Kingdom Guard. "
                        "Точно расшифруй его содержание на русском языке. "
                        "Выведи только текст, без комментариев."
                    )
                }
            ]
        }],
        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 1024}
    }
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()

    candidates = data.get("candidates", [])
    if not candidates:
        raise RuntimeError(f"Пустой ответ от Gemini: {data}")
    return candidates[0]["content"]["parts"][0]["text"].strip()


# ── Транскрипция голосового сообщения ────────────────────────────────────────

async def transcribe_voice(file_url: str) -> str:
    """Скачивает OGG-файл с серверов Telegram и транскрибирует через Gemini."""
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(file_url)
        resp.raise_for_status()
        audio_bytes = resp.content

    return await _gemini_audio(audio_bytes, mime_type="audio/ogg")


# ── Анализ намерения (intent) ─────────────────────────────────────────────────

async def analyze_intent(text: str, today_str: str = None) -> dict:
    """
    Анализирует текст и возвращает dict с полями intent и данными задачи.

    intent варианты:
      - 'add_event'   → date, time, name, notify_admins, notify_players
      - 'add_cyclic'  → day_of_week (0-6), start_time, end_time, name
      - 'daily_plan'  → content, publish_time
      - 'unknown'
    """
    if not today_str:
        today_str = datetime.now().strftime("%d.%m.%Y")

    today_dt = datetime.strptime(today_str, "%d.%m.%Y")
    tomorrow_str = (today_dt + timedelta(days=1)).strftime("%d.%m.%Y")
    day_names = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
    weekday_today = today_dt.weekday()

    prompt = f"""
Ты — умный ассистент администратора игрового клана Kingdom Guard.
Сегодня: {today_str} ({day_names[weekday_today]}). Завтра: {tomorrow_str}.

Администратор написал/надиктовал:
«{text}»

Определи ОДНО намерение (intent):
1. add_event — разовое событие (дата/время + название)
2. add_cyclic — регулярное задание (день недели + время)
3. daily_plan — план на день для игроков
4. unknown — непонятно

Правила извлечения:

add_event:
  name, date (ДД.ММ.ГГГГ, "сегодня"={today_str}, "завтра"={tomorrow_str}), time (ЧЧ:ММ), notify_admins ("30,15,5"), notify_players ("0")

add_cyclic:
  name, day_of_week (0=пн,1=вт,2=ср,3=чт,4=пт,5=сб,6=вс), start_time (ЧЧ:ММ), end_time (ЧЧ:ММ, если нет — +2.5ч)

daily_plan:
  content (красиво с эмодзи и HTML: <b>, <i>, <code>), publish_time (ЧЧ:ММ, по умолч. "08:00")

Ответь СТРОГО JSON без markdown:
{{"intent":"add_event","name":"Башни","date":"{tomorrow_str}","time":"15:00","notify_admins":"30,15,5","notify_players":"0"}}
или
{{"intent":"add_cyclic","name":"Золото","day_of_week":2,"start_time":"20:00","end_time":"22:30"}}
или
{{"intent":"daily_plan","content":"...","publish_time":"08:00"}}
или
{{"intent":"unknown"}}
"""

    try:
        raw = await _gemini_text(prompt)
        return json.loads(_clean_json(raw))
    except Exception as e:
        logger.error(f"[AI] Ошибка analyze_intent: {e}")
        return {"intent": "unknown"}


# ── Генерация плана на день ───────────────────────────────────────────────────

async def generate_daily_plan(raw_text: str, chat_title: str = "альянса") -> str:
    """Форматирует черновик плана в красивый текст для Telegram."""
    prompt = f"""
Ты — помощник администратора клана Kingdom Guard.
Черновик плана на день для альянса «{chat_title}»:
«{raw_text}»

Оформи как красивый «План на день» для Telegram:
- HTML-теги: <b>жирный</b>, <i>курсив</i>, <code>моноширинный</code>
- Эмодзи: ⚔️ бой, 💰 ресурсы, 🛡 защита, 🏆 турнир, ⏰ время, 🔥 важно
- Пронумеруй задачи
- Заголовок с {{date}} в начале
- Сохрани всё упомянутое время и задачи без изменений
- Только то что было в тексте

Верни ТОЛЬКО текст для Telegram, без JSON, без комментариев.
"""

    try:
        return await _gemini_text(prompt)
    except Exception as e:
        logger.error(f"[AI] Ошибка generate_daily_plan: {e}")
        return raw_text
