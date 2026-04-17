"""
ai_handler.py — Интеграция с Google Gemini AI.

Возможности:
  1. Распознавание голосовых сообщений и текста от администраторов.
  2. Генерация «Плана на день» из свободного текста/голоса.
  3. Определение намерения: хочет ли админ добавить событие, план, или просто спрашивает.

Для работы необходима переменная окружения GEMINI_API_KEY.
Получить ключ бесплатно: https://aistudio.google.com/app/apikey
"""

import os
import logging
import tempfile
import httpx

logger = logging.getLogger(__name__)

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

# ── Инициализация SDK ─────────────────────────────────────────────────────────

def _get_model():
    """Возвращает инициализированную модель Gemini. Бросает исключение, если ключа нет."""
    if not GEMINI_API_KEY:
        raise RuntimeError(
            "GEMINI_API_KEY не задан! Добавьте переменную окружения GEMINI_API_KEY. "
            "Получить ключ: https://aistudio.google.com/app/apikey"
        )
    import google.generativeai as genai
    genai.configure(api_key=GEMINI_API_KEY)
    return genai.GenerativeModel("gemini-1.5-flash")


# ── Скачивание и транскрипция голосового сообщения ───────────────────────────

async def transcribe_voice(file_url: str) -> str:
    """
    Скачивает OGG-файл с серверов Telegram и отправляет на транскрипцию в Gemini.
    Возвращает текст или бросает исключение.
    """
    import google.generativeai as genai

    # Скачиваем файл
    async with httpx.AsyncClient() as client:
        resp = await client.get(file_url, timeout=30)
        resp.raise_for_status()
        audio_bytes = resp.content

    # Загружаем в Gemini Files API (временный файл)
    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
        tmp.write(audio_bytes)
        tmp_path = tmp.name

    try:
        genai.configure(api_key=GEMINI_API_KEY)
        model = _get_model()

        # Загружаем файл через Files API
        audio_file = genai.upload_file(tmp_path, mime_type="audio/ogg")

        result = model.generate_content([
            audio_file,
            (
                "Это голосовое сообщение от администратора игрового Telegram-бота Kingdom Guard. "
                "Пожалуйста, точно расшифруй его содержание на русском языке. "
                "Выведи только текст, без комментариев."
            )
        ])
        return result.text.strip()

    finally:
        import os as _os
        _os.unlink(tmp_path)


# ── Анализ намерения (intent) ─────────────────────────────────────────────────

async def analyze_intent(text: str) -> dict:
    """
    Анализирует текст и возвращает dict с полями:
      - intent: 'daily_plan' | 'add_event' | 'question' | 'unknown'
      - content: основной текст/данные (для daily_plan — готовый план)
      - publish_time: время публикации HH:MM (для daily_plan), или None
    """
    model = _get_model()

    prompt = f"""
Ты — умный помощник администратора игрового клана Kingdom Guard (мобильная игра).
Администратор написал или надиктовал следующее:

«{text}»

Определи намерение (intent) из следующих вариантов:
1. daily_plan — человек диктует или пишет план на день для игроков (список задач, событий, что нужно сделать сегодня).
2. add_event — человек хочет добавить разовое событие (называет конкретное событие + время/дату).
3. question — человек задаёт вопрос боту.
4. unknown — ничего из вышеперечисленного.

Если intent = daily_plan:
  - Отформатируй план красиво, сохрани всё смысловое содержание.
  - Добавь эмодзи к каждому пункту (⚔️ для боевых, 💰 для экономики, 🛡 для защиты и т.д.)
  - Если упомянуто время публикации — извлеки его в формате HH:MM, иначе верни "08:00".

Ответь СТРОГО в формате JSON (без markdown-обёрток), например:
{{"intent": "daily_plan", "content": "...", "publish_time": "08:00"}}
или
{{"intent": "unknown", "content": "", "publish_time": null}}
"""

    try:
        result = model.generate_content(prompt)
        raw = result.text.strip()
        # Убираем возможные markdown-обёртки ```json ... ```
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        import json
        return json.loads(raw)
    except Exception as e:
        logger.error(f"[AI] Ошибка анализа намерения: {e}")
        return {"intent": "unknown", "content": text, "publish_time": None}


# ── Генерация плана на день по шаблону ───────────────────────────────────────

async def generate_daily_plan(raw_text: str, chat_title: str = "альянса") -> str:
    """
    Генерирует красиво оформленный «План на день» на основе свободного текста.
    Используется когда intent == 'daily_plan'.
    """
    model = _get_model()

    prompt = f"""
Ты — помощник администратора игрового клана в мобильной игре Kingdom Guard.
Тебе дали черновик плана на день для участников альянса «{chat_title}»:

«{raw_text}»

Задача: оформи это как красивый и понятный «План на день» для Telegram.
Требования:
- Используй HTML-теги Telegram: <b>жирный</b>, <i>курсив</i>, <code>моноширинный</code>
- Добавь тематические эмодзи (⚔️ для атак/боёв, 💰 для сбора ресурсов, 🛡 для защиты, 🏆 для турниров, ⏰ для времени)
- Пронумеруй задачи или сделай список с буллетами
- Сохрани всё упомянутое время и задачи в точности
- Добавь заголовок с датой-плейсхолдером {{date}}
- Сделай общий стиль мотивирующим и чётким
- Не добавляй ничего лишнего, только то что было в тексте

Верни ТОЛЬКО готовый текст для Telegram, без JSON, без комментариев.
"""

    try:
        result = model.generate_content(prompt)
        return result.text.strip()
    except Exception as e:
        logger.error(f"[AI] Ошибка генерации плана: {e}")
        return raw_text
